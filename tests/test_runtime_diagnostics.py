import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from bdf_studio.core import runtime_diagnostics as diag
from bdf_studio.engines import fluidsynth as fluidsynth_engine

ROOT = Path(__file__).resolve().parents[1]


def _make_fake_models(root: Path, data: Path) -> None:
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


def _stub_fluidsynth(monkeypatch, available: bool) -> None:
    monkeypatch.setattr(
        fluidsynth_engine,
        "fluidsynth_status",
        lambda: {
            "available": available,
            "library_installed": available,
            "executable": "/usr/bin/fluidsynth" if available else None,
            "version": "2.2.5" if available else None,
            "soundfont_path": "/usr/share/sounds/sf2/default-GM.sf2" if available else None,
            "detail": "FluidSynth ready." if available else "FluidSynth missing.",
        },
    )


def test_collect_runtime_diagnostics_reports_missing_ffmpeg_and_models(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    monkeypatch.setattr(diag, "find_nvidia_smi", lambda: None)
    monkeypatch.setattr(diag, "query_cuda_visible_nvidia_gpu", lambda: None)
    monkeypatch.setattr(diag.shutil, "which", lambda _name: None)
    monkeypatch.setattr(diag, "is_windows", lambda: False)
    monkeypatch.setattr(diag.importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setitem(sys.modules, "torch", None)
    _stub_fluidsynth(monkeypatch, False)

    result = diag.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=tmp_path / "data")
    assert result["overall_status"] == "missing_required"
    assert result["fixture_mode"] is True
    assert result["gpu"]["status"] == "unavailable"
    assert result["ffmpeg"]["status"] == "missing"
    models = {m["id"]: m for m in result["models"]}
    assert models["soulx_singer"]["status"] == "missing"
    assert models["acestep_15"]["status"] == "missing"
    assert models["piper_tts"]["status"] == "missing"
    assert models["demucs"]["status"] == "missing"
    assert models["faster_whisper"]["status"] == "missing"
    assert models["fluidsynth_gm"]["status"] == "missing"
    assert "GM SF2 SoundFont" in models["fluidsynth_gm"]["missing"]
    assert "official" in result["setup_commands"]
    assert "fluidsynth_install" in result["setup_commands"]
    assert "china_mirror" in result["setup_commands"]
    assert result["warnings"]


def test_collect_runtime_diagnostics_reports_ready_when_all_present(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    _make_fake_models(tmp_path, data)
    monkeypatch.delenv("BDF_STUDIO_CI_SYNTH_FIXTURE", raising=False)
    monkeypatch.delenv("BDF_STUDIO_CI_SYNTH_FIXTURE", raising=False)
    monkeypatch.setattr(diag, "find_nvidia_smi", lambda: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(
        diag,
        "query_cuda_visible_nvidia_gpu",
        lambda: {"name": "Tesla T4", "total_gb": 16.0, "free_gb": 15.2},
    )
    monkeypatch.setattr(diag.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(diag, "is_windows", lambda: False)
    monkeypatch.setattr(diag.importlib.util, "find_spec", lambda _name: object())
    from importlib.metadata import PackageNotFoundError

    def fake_version(pkg: str) -> str:
        # Only the GPU onnxruntime dist is installed on a healthy host; a CPU
        # `onnxruntime` dist co-installed with `onnxruntime-gpu` is a real conflict.
        if pkg in {"torch", "onnxruntime-gpu"}:
            return "2.7.1+cu128"
        raise PackageNotFoundError(pkg)

    monkeypatch.setattr(diag.importlib.metadata, "version", fake_version)
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(__version__="2.7.1+cu128", version=SimpleNamespace(cuda="12.8")),
    )
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(get_available_providers=lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"]),
    )

    def fake_run(cmd, **_kwargs):
        if "-version" in cmd:
            return SimpleNamespace(returncode=0, stdout="ffmpeg version 7.1\n")
        return SimpleNamespace(returncode=0, stdout=" ... rubberband A->A\n ... subtitles V->V\n")

    monkeypatch.setattr(diag.subprocess, "run", fake_run)
    _stub_fluidsynth(monkeypatch, True)

    result = diag.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=data)
    assert result["overall_status"] == "ready"
    assert result["gpu"]["status"] == "ok"
    assert result["gpu"]["torch_cuda_version"] == "12.8"
    assert result["ffmpeg"]["status"] == "ok"
    assert result["ffmpeg"]["has_rubberband"] is True
    assert result["ffmpeg"]["has_subtitles"] is True
    models = {m["id"]: m for m in result["models"]}
    assert all(m["status"] == "ready" for m in models.values())
    assert models["piper_tts"]["installed_voices"] == ["en_US-lessac-medium"]
    assert models["fluidsynth_gm"]["status"] == "ready"
    assert models["faster_whisper"]["status"] == "ready"
    assert result["warnings"] == []


def test_collect_runtime_diagnostics_flags_low_windows_pagefile_and_cpu_torch(
    tmp_path: Path, monkeypatch
):
    data = tmp_path / "data"
    _make_fake_models(tmp_path, data)
    monkeypatch.setattr(diag, "is_windows", lambda: True)
    monkeypatch.setattr(diag, "find_nvidia_smi", lambda: r"C:\Windows\System32\nvidia-smi.exe")
    monkeypatch.setattr(
        diag,
        "query_cuda_visible_nvidia_gpu",
        lambda: {"name": "RTX 4070", "total_gb": 12.0, "free_gb": 11.0},
    )
    monkeypatch.setattr(
        diag,
        "query_windows_memory_commit",
        lambda **_kwargs: {
            "physical_total_gb": 16.0,
            "commit_limit_gb": 18.0,
            "pagefile_headroom_gb": 2.0,
        },
    )
    monkeypatch.setattr(diag.shutil, "which", lambda name: f"C:\\ffmpeg\\{name}.exe")
    monkeypatch.setattr(diag.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(__version__="2.7.1+cpu", version=SimpleNamespace(cuda=None)),
    )
    monkeypatch.setattr(
        diag.subprocess,
        "run",
        lambda cmd, **_kwargs: SimpleNamespace(
            returncode=0, stdout="ffmpeg 7.1\nrubberband\nsubtitles\n"
        ),
    )
    _stub_fluidsynth(monkeypatch, True)

    result = diag.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=data)
    assert result["overall_status"] == "degraded"
    assert result["gpu"]["status"] == "warning"
    assert result["memory"]["status"] == "warning"
    assert result["setup_commands"]["windows_msvc"]
    joined = "\n".join(result["warnings"])
    assert "pagefile" in joined.lower()
    assert "CUDA" in joined


def test_engine_readiness_includes_python_dependencies(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    _make_fake_models(tmp_path, data)
    monkeypatch.setattr(diag, "find_nvidia_smi", lambda: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(diag, "query_cuda_visible_nvidia_gpu", lambda: {"name": "Tesla T4", "total_gb": 16.0, "free_gb": 15.0})
    monkeypatch.setattr(diag.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(diag, "is_windows", lambda: False)
    monkeypatch.setattr(diag.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="ffmpeg 7.1\nrubberband\nsubtitles\n"))
    missing = {"ToJyutping", "torchcodec"}
    monkeypatch.setattr(diag.importlib.util, "find_spec", lambda name: None if name in missing else object())
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(__version__="2.15.0+cu132", version=SimpleNamespace(cuda="13.2")))
    _stub_fluidsynth(monkeypatch, True)

    result = diag.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=data)
    models = {m["id"]: m for m in result["models"]}
    assert models["soulx_preprocess"]["status"] == "partial"
    assert "python module ToJyutping" in models["soulx_preprocess"]["missing"]
    assert models["acestep_15"]["status"] == "partial"
    assert "python module torchcodec" in models["acestep_15"]["missing"]
    assert result["overall_status"] == "degraded"


def test_faster_whisper_cuda_runtime_gap_is_reported(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    _make_fake_models(tmp_path, data)
    monkeypatch.setattr(diag, "find_nvidia_smi", lambda: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(diag, "query_cuda_visible_nvidia_gpu", lambda: {"name": "Tesla T4", "total_gb": 16.0, "free_gb": 15.0})
    monkeypatch.setattr(diag.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(diag, "is_windows", lambda: False)
    monkeypatch.setattr(diag.sys, "platform", "linux")
    monkeypatch.setattr(diag.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="ffmpeg 7.1\nrubberband\nsubtitles\n"))
    monkeypatch.setattr(diag.importlib.util, "find_spec", lambda name: None if name == "nvidia.cublas" else object())
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(__version__="2.15.0+cu132", version=SimpleNamespace(cuda="13.2")))
    _stub_fluidsynth(monkeypatch, True)

    result = diag.collect_runtime_diagnostics(repo_root=tmp_path, data_dir=data)
    models = {m["id"]: m for m in result["models"]}
    assert models["faster_whisper"]["status"] == "partial"
    assert "CUDA runtime module nvidia.cublas" in models["faster_whisper"]["missing"]
    # Overall readiness tracks the core synthesis chain; optional-row gaps remain row-level diagnostics.
    assert result["overall_status"] == "ready"


def test_torch_cuda_version_read_from_package_metadata_file(tmp_path: Path, monkeypatch):
    package = tmp_path / "torch"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "version.py").write_text("__version__ = '2.15.0+cu132'\ncuda = '13.2'\n", encoding="utf-8")
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    monkeypatch.setattr(diag.importlib.util, "find_spec", lambda name: SimpleNamespace(origin=str(package / "__init__.py")) if name == "torch" else None)
    monkeypatch.setattr(diag.importlib.metadata, "version", lambda _pkg: "2.15.0")
    result = diag._inspect_torch_metadata()
    assert result["torch_version"] == "2.15.0+cu132"
    assert result["torch_cuda_version"] == "13.2"


def test_runtime_diagnostics_http_cli_and_mcp_roundtrip(tmp_path: Path, monkeypatch, capsys):
    from bdf_studio import cli, mcp_server
    from bdf_studio.server.app import app

    stub_payload = {
        "overall_status": "degraded",
        "fixture_mode": True,
        "platform": {"os": "linux"},
        "gpu": {"status": "unavailable"},
        "memory": {"status": "ok"},
        "ffmpeg": {"status": "ok"},
        "models": [],
        "setup_commands": {"official": "python scripts/bootstrap_models.py"},
        "warnings": [],
    }
    calls: list[Path | None] = []

    def fake_collect(*, data_dir=None, repo_root=None):
        calls.append(data_dir)
        return stub_payload

    monkeypatch.setattr("bdf_studio.server.app.collect_runtime_diagnostics", fake_collect)
    monkeypatch.setattr(cli, "collect_runtime_diagnostics", fake_collect)
    monkeypatch.setattr(mcp_server, "collect_runtime_diagnostics", fake_collect)

    with TestClient(app) as client:
        response = client.get("/api/system/diagnostics")
    assert response.status_code == 200
    assert response.json()["overall_status"] == "degraded"

    args = cli.build_parser().parse_args(["system-diagnostics"])
    args.func(args)
    cli_json = json.loads(capsys.readouterr().out)
    assert cli_json["overall_status"] == "degraded"

    mcp_json = json.loads(mcp_server.system_diagnostics())
    assert mcp_json["overall_status"] == "degraded"
    assert len(calls) == 3


def test_system_diagnostics_frontend_contract():
    dock = (ROOT / "frontend/src/components/StudioDock.tsx").read_text(encoding="utf-8")
    render_panel = (ROOT / "frontend/src/components/RenderPanel.tsx").read_text(encoding="utf-8")
    panel = (ROOT / "frontend/src/components/SystemDiagnosticsPanel.tsx").read_text(
        encoding="utf-8"
    )
    api_ts = (ROOT / "frontend/src/api.ts").read_text(encoding="utf-8")
    zh = (ROOT / "frontend/src/i18n/zhCN/studioInspector.ts").read_text(encoding="utf-8")

    assert "'system'" in dock
    assert "'system'" in render_panel
    assert "t('Setup')" in render_panel
    assert "SystemDiagnosticsPanel" in render_panel
    assert "'/api/system/diagnostics'" in api_ts
    assert "'Setup': '环境'" in zh

    # Ensure every static t('...') key in SystemDiagnosticsPanel exists in zh-CN dictionary.
    for match in re.finditer(r"\bt\('([^']+)'", panel):
        key = match.group(1)
        assert f"'{key}':" in zh, f"Missing zh-CN translation for {key!r}"
