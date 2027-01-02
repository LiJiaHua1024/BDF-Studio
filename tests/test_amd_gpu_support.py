"""Tests for Windows AMD GPU detection, DirectML Scheme A, ROCm PyTorch bootstrap, and UI contracts."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bdf_studio.core import gpu_detection
from bdf_studio.core import runtime_diagnostics as diag
from bdf_studio.engines import acestep_worker, soulx_worker
from bdf_studio.engines import diffsinger as ds_mod
from bdf_studio.engines import fluidsynth as fluidsynth_engine
from bdf_studio.engines._acestep_runner import resolve_runner_cuda_dtype
from bdf_studio.server.bootstrap_manager import BootstrapInstallManager
from bdf_studio.server.events import EventBus

ROOT = Path(__file__).resolve().parents[1]


def _load_bootstrap():
    spec = importlib.util.spec_from_file_location("bootstrap_models_amd_test", ROOT / "scripts" / "bootstrap_models.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_amd_rocm_windows_gpu_matrix_and_override(monkeypatch):
    monkeypatch.delenv("BDF_STUDIO_FORCE_AMD_ROCM", raising=False)
    for supported in (
        "AMD Radeon RX 9070 XT",
        "AMD Radeon RX 9060 XT",
        "AMD Radeon AI PRO R9700",
        "AMD Radeon RX 7900 XTX",
        "AMD Radeon RX 7800 XT",
        "AMD Radeon RX 7700 XT",
        "AMD Radeon PRO W7900",
        "AMD Radeon(TM) 8060S Graphics",
        "AMD Radeon(TM) 8050S Graphics",
        "AMD Radeon(TM) 890M Graphics",
    ):
        assert gpu_detection.is_amd_gpu_rocm_windows_supported(supported), supported

    for unsupported in (
        "AMD Radeon RX 6700 XT",
        "AMD Radeon RX 6800 XT",
        "AMD Radeon RX 5700 XT",
        "Radeon RX 580 Series",
        "AMD Radeon(TM) 780M Graphics",
        "Microsoft Basic Render Driver",
        "",
    ):
        assert not gpu_detection.is_amd_gpu_rocm_windows_supported(unsupported), unsupported

    monkeypatch.setenv("BDF_STUDIO_FORCE_AMD_ROCM", "1")
    assert gpu_detection.is_amd_gpu_rocm_windows_supported("AMD Radeon RX 6700 XT")


def test_amd_driver_version_comparison():
    assert gpu_detection.is_amd_driver_rocm_ready("26.2.2") is True
    assert gpu_detection.is_amd_driver_rocm_ready("26.5.1") is True
    assert gpu_detection.is_amd_driver_rocm_ready("27.1.0") is True
    assert gpu_detection.is_amd_driver_rocm_ready("26.2.1") is False
    assert gpu_detection.is_amd_driver_rocm_ready("25.11.1") is False
    assert gpu_detection.is_amd_driver_rocm_ready(None) is None
    assert gpu_detection.is_amd_driver_rocm_ready("unknown") is None


def test_select_best_hardware_adapter_prefers_discrete_and_skips_software():
    adapters = [
        {
            "adapter_index": 0,
            "name": "AMD Radeon(TM) Graphics",
            "vendor": "amd",
            "is_software": False,
            "dedicated_vram_gb": 0.5,
            "total_gb": 16.0,
            "free_gb": 15.0,
        },
        {
            "adapter_index": 1,
            "name": "AMD Radeon RX 9070 XT",
            "vendor": "amd",
            "is_software": False,
            "dedicated_vram_gb": 16.0,
            "total_gb": 16.0,
            "free_gb": 14.8,
        },
        {
            "adapter_index": 2,
            "name": "Microsoft Basic Render Driver",
            "vendor": "other",
            "is_software": True,
            "dedicated_vram_gb": 0.0,
            "total_gb": 16.0,
            "free_gb": 16.0,
        },
    ]
    best = gpu_detection._select_best_hardware_adapter(adapters)
    assert best is not None
    assert best["name"] == "AMD Radeon RX 9070 XT"
    assert best["adapter_index"] == 1

    # Software-only environment returns None
    assert gpu_detection._select_best_hardware_adapter([adapters[2]]) is None


def _make_fake_models_for_diag(root: Path, data: Path) -> None:
    soulx = root / "external" / "SoulX-Singer"
    (soulx / "cli").mkdir(parents=True)
    (soulx / "cli" / "inference.py").write_text("# stub\n", encoding="utf-8")
    ckpt = soulx / "pretrained_models" / "SoulX-Singer"
    ckpt.mkdir(parents=True)
    (ckpt / "model.pt").write_bytes(b"pt")
    (ckpt / "model-svc.pt").write_bytes(b"pt")
    prep = soulx / "pretrained_models" / "SoulX-Singer-Preprocess"
    prep.mkdir(parents=True)
    (prep / "config.yaml").write_text("ok: true\n", encoding="utf-8")

    acestep = root / "external" / "ACE-Step-1.5"
    (acestep / "acestep").mkdir(parents=True)
    (acestep / "cli.py").write_text("# stub\n", encoding="utf-8")
    (acestep / "acestep" / "inference.py").write_text("# stub\n", encoding="utf-8")
    for name in ("acestep-v15-turbo", "acestep-v15-base"):
        d = acestep / "checkpoints" / name
        d.mkdir(parents=True)
        (d / "model.safetensors").write_bytes(b"st")

    voices = data / "speech_voices"
    voices.mkdir(parents=True)
    (voices / "en_US-lessac-medium.onnx").write_bytes(b"onnx")


def _stub_ready_host(monkeypatch) -> None:
    monkeypatch.delenv("BDF_STUDIO_CI_SYNTH_FIXTURE", raising=False)
    monkeypatch.delenv("bdf_studio_ci_synth_fixture", raising=False)
    monkeypatch.setattr(diag, "is_windows", lambda: True)
    monkeypatch.setattr(diag, "find_nvidia_smi", lambda: None)
    monkeypatch.setattr(diag, "query_cuda_visible_nvidia_gpu", lambda: None)
    monkeypatch.setattr(
        diag,
        "query_windows_memory_commit",
        lambda **_kw: {"physical_total_gb": 32.0, "commit_limit_gb": 48.0, "pagefile_headroom_gb": 16.0},
    )
    monkeypatch.setattr(
        diag,
        "_collect_windows_vc_redist_status",
        lambda **_kw: {"status": "ok", "dll_path": "vcruntime140_1.dll", "detail": "ok", "install_hint": ""},
    )
    monkeypatch.setattr(diag.shutil, "which", lambda name: f"C:\\ffmpeg\\{name}.exe")
    monkeypatch.setattr(
        diag.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="ffmpeg 7.1\nrubberband\nsubtitles\n"),
    )
    monkeypatch.setattr(
        fluidsynth_engine,
        "fluidsynth_status",
        lambda: {
            "available": True,
            "library_installed": True,
            "executable": None,
            "version": "2.4",
            "soundfont_path": "gm.sf2",
            "detail": "ok",
        },
    )


def test_runtime_diagnostics_supported_amd_rocm_windows_ready(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    _make_fake_models_for_diag(tmp_path, data)
    _stub_ready_host(monkeypatch)
    monkeypatch.setattr(
        diag,
        "detect_windows_non_nvidia_gpu",
        lambda: {
            "name": "AMD Radeon RX 9070 XT",
            "vendor": "amd",
            "total_gb": 16.0,
            "free_gb": 14.5,
            "adapter_index": 0,
            "rocm_supported": True,
            "directml_supported": True,
            "compute_supported": True,
            "driver_version": "26.2.2",
            "min_driver_version": "26.2.2",
            "driver_ok": True,
            "driver_download_url": gpu_detection.AMD_WINDOWS_DRIVER_URL_EN,
        },
    )
    # torchao and torchcodec are intentionally absent on Windows ROCm; ACE-Step must still be ready.
    absent = {"torchao", "torchcodec"}
    monkeypatch.setattr(diag.importlib.util, "find_spec", lambda name: None if name in absent else object())
    from importlib.metadata import PackageNotFoundError

    def fake_version(pkg: str) -> str:
        if pkg in {"torch", "onnxruntime-directml"}:
            return "1.24.4"
        raise PackageNotFoundError(pkg)

    monkeypatch.setattr(diag.importlib.metadata, "version", fake_version)
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(__version__="2.9.1+rocm7.2.1", version=SimpleNamespace(cuda=None, hip="7.2.1")),
    )
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(get_available_providers=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"]),
    )

    result = diag.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=data)
    assert result["overall_status"] == "ready"
    assert result["gpu"]["status"] == "ok"
    assert result["gpu"]["vendor"] == "amd"
    assert result["gpu"]["torch_hip_version"] == "7.2.1"
    assert result["gpu"]["rocm_supported"] is True
    assert result["diffsinger"]["active_backend"] == "directml"
    assert result["diffsinger"]["onnxruntime_gpu_ready"] is True
    models = {m["id"]: m for m in result["models"]}
    assert models["acestep_15"]["status"] == "ready"
    assert result["warnings"] == []


def test_runtime_diagnostics_outdated_amd_driver_and_legacy_amd(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    _stub_ready_host(monkeypatch)
    monkeypatch.setattr(diag.importlib.util, "find_spec", lambda name: object() if name == "onnxruntime" else None)
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(get_available_providers=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"]),
    )

    # 1. Outdated AMD driver on RX 7900 XT
    monkeypatch.setattr(
        diag,
        "detect_windows_non_nvidia_gpu",
        lambda: {
            "name": "AMD Radeon RX 7900 XT",
            "vendor": "amd",
            "total_gb": 20.0,
            "free_gb": 18.0,
            "adapter_index": 0,
            "rocm_supported": True,
            "directml_supported": True,
            "compute_supported": True,
            "driver_version": "25.11.1",
            "min_driver_version": "26.2.2",
            "driver_ok": False,
            "driver_download_url": gpu_detection.AMD_WINDOWS_DRIVER_URL_EN,
        },
    )
    outdated = diag.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=data)
    assert outdated["gpu"]["driver_ok"] is False
    assert outdated["gpu"]["status"] == "warning"
    assert any("25.11.1" in w for w in outdated["warnings"])

    # 2. Legacy AMD RX 6700 XT (DirectML only, no misleading bootstrap nag)
    monkeypatch.setattr(
        diag,
        "detect_windows_non_nvidia_gpu",
        lambda: {
            "name": "AMD Radeon RX 6700 XT",
            "vendor": "amd",
            "total_gb": 12.0,
            "free_gb": 10.9,
            "adapter_index": 0,
            "rocm_supported": False,
            "directml_supported": True,
            "compute_supported": False,
            "driver_version": "26.2.2",
            "min_driver_version": None,
            "driver_ok": True,
            "driver_download_url": gpu_detection.AMD_WINDOWS_DRIVER_URL_EN,
        },
    )
    legacy = diag.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=data)
    assert legacy["gpu"]["compute_supported"] is False
    assert legacy["gpu"]["directml_supported"] is True
    assert legacy["diffsinger"]["active_backend"] == "directml"
    assert not any("bootstrap_models.py" in w for w in legacy["warnings"])


def test_diffsinger_skips_software_directml_and_passes_device_id(tmp_path: Path, monkeypatch):
    lib = ds_mod.DiffSingerLibrary(data_dir=tmp_path)
    engine = ds_mod.DiffSingerEngine(library=lib, force_cpu=False)
    monkeypatch.delenv("BDF_STUDIO_DIFFSINGER_PROVIDER", raising=False)
    monkeypatch.setattr(ds_mod, "is_windows", lambda: True)
    monkeypatch.setattr(ds_mod.ort, "get_available_providers", lambda: ["DmlExecutionProvider", "CPUExecutionProvider"])

    # Software-only adapter falls back cleanly to CPU in auto mode.
    monkeypatch.setattr(ds_mod, "has_hardware_directml_adapter", lambda: False)
    assert engine._providers() == ("CPUExecutionProvider",)

    # Hardware adapter selects DirectML and binds preferred device_id.
    monkeypatch.setattr(ds_mod, "has_hardware_directml_adapter", lambda: True)
    monkeypatch.setattr(ds_mod, "preferred_directml_device_id", lambda: 1)
    providers = engine._providers()
    assert providers == ("DmlExecutionProvider", "CPUExecutionProvider")
    built = engine._build_provider_list(providers)
    assert built[0] == ("DmlExecutionProvider", {"device_id": 1})


def test_rocm_sm_capability_and_miopen_runtime_policy(monkeypatch):
    fake_rdna3 = SimpleNamespace(
        version=SimpleNamespace(cuda=None, hip="7.2.1"),
        cuda=SimpleNamespace(is_available=lambda: True, get_device_capability=lambda _idx: (11, 0)),
        backends=SimpleNamespace(
            cudnn=SimpleNamespace(benchmark=False, allow_tf32=False),
            cuda=SimpleNamespace(matmul=SimpleNamespace(allow_tf32=False)),
        ),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_rdna3)
    monkeypatch.delenv("MIOPEN_FIND_MODE", raising=False)

    assert soulx_worker._probe_cuda_sm_major("cuda") == (True, 11)
    assert acestep_worker._probe_cuda_sm_major("auto") == (True, 11)
    state = soulx_worker._configure_torch_runtime("cuda")
    assert state["rocm"] is True
    assert state["tf32"] is False
    assert state["cudnn_benchmark"] is False
    assert fake_rdna3.backends.cudnn.benchmark is False
    assert soulx_worker.os.environ.get("MIOPEN_FIND_MODE") == "FAST"

    # RDNA2 (major 10) maps below 8 so both workers keep FP32 safely.
    fake_rdna2 = SimpleNamespace(
        version=SimpleNamespace(cuda=None, hip="7.2.1"),
        cuda=SimpleNamespace(is_available=lambda: True, get_device_capability=lambda _idx: (10, 3)),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_rdna2)
    assert soulx_worker._probe_cuda_sm_major("cuda") == (True, 7)
    assert acestep_worker._probe_cuda_sm_major("auto") == (True, 7)
    assert resolve_runner_cuda_dtype("auto") == "float32"


def test_bootstrap_rocm_requirements_directml_and_nvidia_cleanup(tmp_path: Path):
    bootstrap = _load_bootstrap()
    req = tmp_path / "requirements.txt"
    req.write_text(
        "torch==2.7.1\ntorchaudio==2.7.1\ntorchvision==0.22.1\ntorchao>=0.8\ntorchcodec>=0.2\nflash-attn\nlibrosa>=0.10\n",
        encoding="utf-8",
    )
    filtered = bootstrap._requirements_for_local_hardware(req, rocm_windows=True)
    text = filtered.read_text(encoding="utf-8")
    for banned in ("torch==", "torchaudio", "torchvision", "torchao", "torchcodec", "flash-attn"):
        assert banned not in text
    assert "librosa>=0.10" in text

    # Scheme A upgrade safety: NVIDIA host uninstalls onnxruntime-directml before installing onnxruntime-gpu.
    uninstalled: list[list[str]] = []
    installed: list[list[str]] = []
    with (
        patch.object(bootstrap, "find_nvidia_smi", return_value="nvidia-smi"),
        patch.object(
            bootstrap,
            "_probe_onnxruntime_status_subprocess",
            side_effect=[
                {"has_cpu_dist": False, "has_gpu_dist": False, "has_dml_dist": True, "providers": ["DmlExecutionProvider", "CPUExecutionProvider"], "torch_cuda": "12.8"},
                {"has_cpu_dist": False, "has_gpu_dist": True, "has_dml_dist": False, "providers": ["CUDAExecutionProvider", "CPUExecutionProvider"], "torch_cuda": "12.8"},
            ],
        ),
        patch.object(bootstrap, "pip_uninstall_packages", side_effect=lambda pkgs: uninstalled.append(list(pkgs))),
        patch.object(bootstrap, "pip_install_packages", side_effect=lambda pkgs, _m="": installed.append(list(pkgs))),
    ):
        assert bootstrap._ensure_nvidia_onnxruntime_gpu() is True
    assert uninstalled == [["onnxruntime-directml"]]
    assert installed == [["onnxruntime-gpu>=1.20,<1.27"]]

    # Windows non-NVIDIA host ensures onnxruntime-directml cleanly.
    uninstalled.clear()
    installed.clear()
    with (
        patch.object(bootstrap, "is_windows", return_value=True),
        patch.object(
            bootstrap,
            "_probe_onnxruntime_status_subprocess",
            side_effect=[
                {"has_cpu_dist": True, "has_gpu_dist": False, "has_dml_dist": False, "providers": ["CPUExecutionProvider"], "torch_cuda": None},
                {"has_cpu_dist": False, "has_gpu_dist": False, "has_dml_dist": True, "providers": ["DmlExecutionProvider", "CPUExecutionProvider"], "torch_cuda": None},
            ],
        ),
        patch.object(bootstrap, "pip_uninstall_packages", side_effect=lambda pkgs: uninstalled.append(list(pkgs))),
        patch.object(bootstrap, "pip_install_packages", side_effect=lambda pkgs, _m="": installed.append(list(pkgs))),
    ):
        assert bootstrap._ensure_windows_onnxruntime_directml() is True
    assert uninstalled == [["onnxruntime"]]
    assert installed == [["onnxruntime-directml>=1.20,<1.27"]]


def test_bootstrap_manager_preflight_blocks_outdated_or_legacy_amd_and_supports_directml(tmp_path: Path, monkeypatch):
    bus = EventBus()
    mgr = BootstrapInstallManager(tmp_path, bus)

    cmd = mgr._default_command(
        profile="directml",
        use_china_mirror=True,
        install_deps=True,
        hf_endpoint="",
        pypi_mirror="",
    )
    assert "--ensure-ort-dml" in cmd
    assert "--pypi-mirror" in cmd

    monkeypatch.setattr("bdf_studio.server.bootstrap_manager.is_windows", lambda: True)
    monkeypatch.setattr(
        "bdf_studio.server.bootstrap_manager.detect_primary_gpu",
        lambda: {
            "name": "AMD Radeon RX 7900 XT",
            "vendor": "amd",
            "rocm_supported": True,
            "compute_supported": True,
            "driver_version": "25.11.1",
            "driver_ok": False,
        },
    )
    with pytest.raises(ValueError, match="26.2.2"):
        mgr.start(profile="vocal", install_deps=True)

    monkeypatch.setattr(
        "bdf_studio.server.bootstrap_manager.detect_primary_gpu",
        lambda: {
            "name": "AMD Radeon RX 6700 XT",
            "vendor": "amd",
            "rocm_supported": False,
            "compute_supported": False,
            "driver_ok": True,
        },
    )
    with pytest.raises(ValueError, match="does not support"):
        mgr.start(profile="full", install_deps=True)


def test_stage_tauri_windows_runtime_bundles_directml():
    text = (ROOT / "scripts" / "stage_tauri_windows_runtime.py").read_text(encoding="utf-8")
    assert "onnxruntime-directml" in text
    assert "DmlExecutionProvider" in text
