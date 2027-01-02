"""Tests for persistent isolated AI engine environment, directory settings, and worker routing."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from bdf_studio.core import engine_env
from bdf_studio.core.models import Note, Project, Track
from bdf_studio.engines import diffsinger_worker, speech
from bdf_studio.server import app as server_app
from bdf_studio.server.bootstrap_manager import BootstrapInstallManager


def _clear_engine_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "BDF_STUDIO_RUNTIME_MODE",
        "BDF_STUDIO_AI_ROOT",
        "BDF_STUDIO_EXTERNAL_DIR",
        "BDF_STUDIO_ENGINE_ENV_DIR",
        "BDF_STUDIO_DATA_DIR",
        "BDF_STUDIO_DIFFSINGER_CPU",
        "BDF_STUDIO_DIFFSINGER_PROVIDER",
        "ACESTEP_DTYPE",
        "BDF_STUDIO_ACESTEP_PRECISION",
        "BDF_STUDIO_ACESTEP_OFFLOAD",
    ):
        monkeypatch.delenv(key, raising=False)
    engine_env.invalidate_engine_env_cache()


def _seed_ai_content(root: Path) -> None:
    ext = root / "external" / "SoulX-Singer"
    ext.mkdir(parents=True, exist_ok=True)
    (ext / "cli.py").write_text("# sentinel\n", encoding="utf-8")


def test_runtime_mode_distinguishes_bundled_from_temp_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_engine_env(monkeypatch)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))
    assert engine_env.is_bundled_runtime() is False
    assert engine_env.external_dir() == (engine_env.REPO_ROOT / "external").resolve()

    monkeypatch.setenv("BDF_STUDIO_RUNTIME_MODE", "bundled")
    assert engine_env.is_bundled_runtime() is True
    assert engine_env.external_dir() == (tmp_path / "data" / "ai" / "external").resolve()
    assert engine_env.engine_env_dir() == (tmp_path / "data" / "ai" / "envs" / engine_env.python_minor_tag()).resolve()


def test_path_override_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_engine_env(monkeypatch)
    data_dir = tmp_path / "data"
    custom_ai = tmp_path / "d_drive_ai"
    custom_ext = tmp_path / "existing_external"
    custom_env = tmp_path / "custom_py"
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BDF_STUDIO_RUNTIME_MODE", "bundled")

    engine_env.update_ai_root_setting(custom_ai, data_dir=data_dir)
    assert engine_env.ai_root_dir(data_dir) == custom_ai.resolve()
    assert engine_env.external_dir(data_dir) == (custom_ai / "external").resolve()

    monkeypatch.setenv("BDF_STUDIO_EXTERNAL_DIR", str(custom_ext))
    monkeypatch.setenv("BDF_STUDIO_ENGINE_ENV_DIR", str(custom_env))
    assert engine_env.external_dir(data_dir) == custom_ext.resolve()
    assert engine_env.engine_env_dir(data_dir) == custom_env.resolve()


def test_previous_ai_root_state_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_engine_env(monkeypatch)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BDF_STUDIO_RUNTIME_MODE", "bundled")

    dir_a = tmp_path / "dir_a_中文"
    dir_b = tmp_path / "dir_b"
    dir_c = tmp_path / "dir_c"
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)
    dir_c.mkdir(parents=True)

    # Empty -> Empty: must not emit migration hint.
    s1 = engine_env.update_ai_root_setting(dir_a, data_dir=data_dir)
    assert s1["previous_ai_root"] == ""
    assert s1["previous_ai_root_has_files"] is False

    # Seed content in A, then switch to empty B -> record A persistently.
    _seed_ai_content(dir_a)
    s2 = engine_env.update_ai_root_setting(dir_b, data_dir=data_dir)
    assert s2["previous_ai_root"] == str(dir_a.resolve())
    assert s2["previous_ai_root_has_files"] is True

    # Reload from disk simulates app restart: hint must survive.
    s2_reload = engine_env.get_engine_settings(data_dir)
    assert s2_reload["previous_ai_root"] == str(dir_a.resolve())
    assert s2_reload["previous_ai_root_has_files"] is True

    # Switching from empty B -> empty C must keep A instead of overwriting with empty B.
    s3 = engine_env.update_ai_root_setting(dir_c, data_dir=data_dir)
    assert s3["previous_ai_root"] == str(dir_a.resolve())
    assert s3["previous_ai_root_has_files"] is True

    # Once C receives content, hint clears automatically.
    _seed_ai_content(dir_c)
    s4 = engine_env.get_engine_settings(data_dir)
    assert s4["previous_ai_root"] == ""
    assert s4["previous_ai_root_has_files"] is False

    # Switch back from C (has content) -> empty B, then switch back to C -> clears.
    s5 = engine_env.update_ai_root_setting(dir_b, data_dir=data_dir)
    assert s5["previous_ai_root"] == str(dir_c.resolve())
    s6 = engine_env.update_ai_root_setting(dir_c, data_dir=data_dir)
    assert s6["previous_ai_root"] == ""

    # Deleting/emptying previous root clears hint automatically.
    engine_env.update_ai_root_setting(dir_b, data_dir=data_dir)
    marker = dir_c / "external" / "SoulX-Singer" / "cli.py"
    marker.unlink()
    s7 = engine_env.get_engine_settings(data_dir)
    assert s7["previous_ai_root"] == ""
    assert s7["previous_ai_root_has_files"] is False


def test_ensure_engine_python_env_copies_and_filters_site_packages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_engine_env(monkeypatch)
    fake_src = tmp_path / "base_py"
    sp = fake_src / "Lib" / "site-packages"
    sp.mkdir(parents=True)
    (sp / "pip").mkdir()
    (sp / "pip" / "__init__.py").write_text("", encoding="utf-8")
    (sp / "onnxruntime_directml-1.24.4.dist-info").mkdir()
    (sp / "bdf_studio").mkdir()
    (sp / "numpy").mkdir()
    (fake_src / "python.exe").write_bytes(b"fake")

    called_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        called_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(engine_env.subprocess, "run", _fake_run)
    monkeypatch.setattr(engine_env, "is_windows", lambda: True)

    target = tmp_path / "用户目录" / "ai" / "envs" / "py312"
    py_exe = engine_env.ensure_engine_python_env(target, source_python_root=fake_src)
    assert py_exe == target / "python.exe"
    assert (target / "Lib" / "site-packages" / "pip").is_dir()
    assert not (target / "Lib" / "site-packages" / "onnxruntime_directml-1.24.4.dist-info").exists()
    assert not (target / "Lib" / "site-packages" / "bdf_studio").exists()
    assert not (target / "Lib" / "site-packages" / "numpy").exists()
    assert not (target / "pyvenv.cfg").exists()
    assert len(called_cmds) == 2


def test_manifest_compatibility_and_no_downgrade_from_full(tmp_path: Path) -> None:
    env_dir = tmp_path / "envs" / "py312"
    engine_env.write_engine_manifest(env_dir, profile="full", gpu_backend="cuda", app_version="0.2.2")
    manifest = engine_env.read_engine_manifest(env_dir)
    assert manifest is not None
    assert manifest["profile"] == "full"
    assert engine_env.evaluate_manifest_compatibility(manifest) == (True, False)

    # Re-running vocal repair must not downgrade a full manifest.
    engine_env.write_engine_manifest(env_dir, profile="vocal", gpu_backend="cuda", app_version="0.2.2")
    assert engine_env.read_engine_manifest(env_dir)["profile"] == "full"

    # Bumping engine_abi triggers needs_upgrade.
    engine_env.write_engine_manifest(
        env_dir,
        profile="full",
        gpu_backend="cuda",
        app_version="0.3.0",
        engine_abi=engine_env.ENGINE_ABI_VERSION + 1,
    )
    assert engine_env.evaluate_manifest_compatibility(engine_env.read_engine_manifest(env_dir)) == (False, True)


def test_bootstrap_models_base_deps_and_downloader_import_without_httpx(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    import scripts.bootstrap_models as bm

    deps = bm._load_engine_base_dependencies(engine_env.REPO_ROOT)
    names = {bm._requirement_pkg_name(item) for item in deps}
    assert "onnxruntime" not in names
    assert "fastapi" not in names
    assert "uvicorn" not in names
    assert "mcp" not in names
    assert "numpy" in names
    assert "scipy" in names
    assert "pydantic" in names
    assert "librosa" in names
    assert "pyloudnorm" in names
    assert "piper-tts" in names

    # Confirm downloader module imports cleanly even if httpx is absent,
    # then restore module state cleanly so subsequent tests see real httpx.
    import bdf_studio.engines.downloader as dl

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "httpx", None)
        importlib.reload(dl)
        assert dl.httpx is None
        assert callable(dl.external_dir)
    importlib.reload(dl)
    assert dl.httpx is not None


def test_bootstrap_manager_default_command_bundled_uses_no_editable_self(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_engine_env(monkeypatch)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BDF_STUDIO_RUNTIME_MODE", "bundled")
    mgr = BootstrapInstallManager(engine_env.REPO_ROOT, event_bus=None, data_dir=data_dir)
    cmd = mgr._default_command(
        profile="vocal",
        use_china_mirror=False,
        install_deps=True,
        hf_endpoint="",
        pypi_mirror="",
        target_python=str(tmp_path / "py312" / "python.exe"),
    )
    assert "--no-editable-self" in cmd
    assert "--external-dir" in cmd
    assert "--cache-dir" in cmd
    assert "--manifest-path" in cmd
    assert "-e" not in cmd
    assert str(tmp_path / "data" / "ai" / "external") in cmd
    assert str(tmp_path / "data" / "ai" / "cache") in cmd


def test_diffsinger_worker_routing_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_engine_env(monkeypatch)
    monkeypatch.setattr(diffsinger_worker, "is_isolated_engine_python", lambda: True)
    monkeypatch.setattr(
        diffsinger_worker,
        "probe_engine_env",
        lambda: {"onnxruntime": {"providers": ["CUDAExecutionProvider", "CPUExecutionProvider"], "package_conflict": False}},
    )
    assert diffsinger_worker.should_use_diffsinger_worker() is True
    assert diffsinger_worker.should_use_diffsinger_worker(force_cpu=True) is False

    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PROVIDER", "directml")
    assert diffsinger_worker.should_use_diffsinger_worker() is False
    monkeypatch.delenv("BDF_STUDIO_DIFFSINGER_PROVIDER")

    monkeypatch.setattr(
        diffsinger_worker,
        "probe_engine_env",
        lambda: {"onnxruntime": {"providers": ["DmlExecutionProvider", "CPUExecutionProvider"], "package_conflict": False}},
    )
    assert diffsinger_worker.should_use_diffsinger_worker() is False


def test_diffsinger_worker_protocol_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_worker_py = tmp_path / "fake_worker.py"
    fake_worker_py.write_text(
        "import json, sys, numpy as np, soundfile as sf\n"
        "from pathlib import Path\n"
        "for raw in sys.stdin:\n"
        "    req = json.loads(raw)\n"
        "    cmd = req['cmd']\n"
        "    if cmd == 'shutdown':\n"
        "        print(json.dumps({'ok': True, 'result': {}}), flush=True)\n"
        "        break\n"
        "    if cmd == 'status':\n"
        "        print(json.dumps({'ok': True, 'result': {'active_provider': 'CUDAExecutionProvider'}}), flush=True)\n"
        "    elif cmd == 'synthesize':\n"
        "        print(json.dumps({'event': 'progress', 'progress': 0.5, 'message': 'halfway'}), flush=True)\n"
        "        audio = np.full(100, 0.25, dtype=np.float32)\n"
        "        sf.write(req['output_path'], audio, 44100, subtype='PCM_24')\n"
        "        np.savez(req['meta_npz'], predicted_times=np.array([0.0, 0.01], dtype=np.float32), predicted_f0_hz=np.array([220.0, 220.0], dtype=np.float32), predicted_midi=np.array([57.0, 57.0], dtype=np.float32))\n"
        "        print(json.dumps({'ok': True, 'result': {'sample_rate': 44100, 'voicebank_id': 'vb1', 'vocoder_id': 'voc1', 'expression_mode': 'neural_variance', 'neural_channels': ['energy'], 'phoneme_timings': [], 'stage_timings_ms': {'total_ms': 1.0}}}), flush=True)\n",
        encoding="utf-8",
    )
    mgr = diffsinger_worker.DiffSingerWorkerManager(
        voicebanks_dir=tmp_path / "vbs",
        vocoders_dir=tmp_path / "vocs",
        idle_timeout_s=0,
    )
    monkeypatch.setattr(diffsinger_worker, "engine_python_executable", lambda: sys.executable)

    def _spawn():
        import subprocess as _sp

        proc = _sp.Popen(
            [sys.executable, str(fake_worker_py)],
            stdin=_sp.PIPE,
            stdout=_sp.PIPE,
            stderr=_sp.PIPE,
            text=True,
            encoding="utf-8",
        )
        mgr._proc = proc
        return proc

    monkeypatch.setattr(mgr, "_spawn_locked", _spawn)
    project = Project(title="t")
    track = Track(name="v", type="vocal", notes=[Note(lyric="a", start_ticks=0, duration_ticks=480, pitch=60)])
    progress_events: list[tuple[float, str]] = []
    out_wav = tmp_path / "out.wav"
    res = mgr.synthesize(
        project,
        track,
        out_wav,
        progress=lambda p, m: progress_events.append((p, m)),
    )
    assert out_wav.is_file()
    assert res["voicebank_id"] == "vb1"
    assert res["audio"].size == 100
    assert res["predicted_f0_hz"].tolist() == [220.0, 220.0]
    assert progress_events == [(0.5, "halfway")]
    assert mgr.status()["active_provider"] == "CUDAExecutionProvider"
    assert mgr.unload() == 1


def test_speech_zh_delegates_to_engine_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    voices_root = tmp_path / "voices"
    voices_root.mkdir()
    (voices_root / "zh_CN-huayan-medium.onnx").write_bytes(b"m")
    (voices_root / "zh_CN-huayan-medium.onnx.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(speech, "_missing_piper_zh_dependencies", lambda: ["g2pw"])
    monkeypatch.setattr(speech, "is_isolated_engine_python", lambda: True)
    monkeypatch.setattr(speech, "_missing_piper_zh_dependencies_in_engine_env", lambda: [])
    monkeypatch.setattr(speech, "engine_python_executable", lambda: str(tmp_path / "envs" / "py312" / "python.exe"))
    captured: dict[str, object] = {}

    def _fake_run_cancellable(cmd, token=None, **kwargs):
        captured["cmd"] = cmd
        req = json.loads(Path(cmd[-1]).read_text(encoding="utf-8"))
        import soundfile as sf

        sf.write(req["output_wav"], np.full(64, 0.2, dtype=np.float32), 22050, subtype="PCM_24")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(speech, "run_cancellable", _fake_run_cancellable)
    eng = speech.PiperSpeechEngine(voices_root)
    samples, sr = eng._synthesize_turn_audio("zh_CN-huayan-medium", "你好", 1.0)
    assert sr == 22050
    assert samples.size == 64
    assert captured["cmd"][1:4] == ["-m", "bdf_studio.engines.speech", "--synthesize-json"]


def test_engine_env_api_security_and_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_engine_env(monkeypatch)
    monkeypatch.setattr(server_app, "DATA", tmp_path / "data")
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(server_app, "is_remote_mode", lambda: True)
    monkeypatch.setattr(server_app, "_API_TOKEN_OVERRIDE", "test-secret-token")
    client = TestClient(server_app.app)
    r_unauth = client.put("/api/system/engine-env", json={"ai_root": str(tmp_path / "x")})
    assert r_unauth.status_code == 401
    r_remote = client.put(
        "/api/system/engine-env",
        json={"ai_root": str(tmp_path / "x")},
        headers={"Authorization": "Bearer test-secret-token"},
    )
    assert r_remote.status_code == 403
    monkeypatch.setattr(server_app, "_API_TOKEN_OVERRIDE", None)

    monkeypatch.setattr(server_app, "is_remote_mode", lambda: False)
    r_source = client.put("/api/system/engine-env", json={"ai_root": str(tmp_path / "x")})
    assert r_source.status_code == 409

    monkeypatch.setenv("BDF_STUDIO_RUNTIME_MODE", "bundled")
    r_rel = client.put("/api/system/engine-env", json={"ai_root": "relative/path"})
    assert r_rel.status_code == 422

    target = tmp_path / "custom_ai"
    r_ok = client.put("/api/system/engine-env", json={"ai_root": str(target)})
    assert r_ok.status_code == 200
    assert Path(r_ok.json()["ai_root"]) == target.resolve()

    r_reset = client.put("/api/system/engine-env", json={"reset": True})
    assert r_reset.status_code == 200
    assert r_reset.json()["is_default_ai_root"] is True


def test_windows_installer_ps1_scripts_are_ascii_and_parse() -> None:
    for rel in ("src-tauri/windows/stop-processes.ps1", "src-tauri/windows/cleanup-ai-root.ps1"):
        script = engine_env.REPO_ROOT / rel
        raw = script.read_bytes()
        assert all(b < 128 for b in raw), f"{rel} must stay strictly ASCII for PowerShell 5.1"
    if sys.platform == "win32":
        for rel in ("src-tauri/windows/stop-processes.ps1", "src-tauri/windows/cleanup-ai-root.ps1"):
            script = engine_env.REPO_ROOT / rel
            check = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"$errors = $null; [System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$null, [ref]$errors) | Out-Null; if ($errors.Count) {{ $errors | ForEach-Object {{ $_.Message }}; exit 1 }}",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert check.returncode == 0, f"PS parse errors in {rel}: {check.stdout} {check.stderr}"


def test_engine_env_update_refreshes_all_engines_and_blocks_during_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_engine_env(monkeypatch)
    data_dir = tmp_path / "data"
    monkeypatch.setattr(server_app, "DATA", data_dir)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BDF_STUDIO_RUNTIME_MODE", "bundled")
    monkeypatch.setattr(server_app, "is_remote_mode", lambda: False)

    client = TestClient(server_app.app)

    # Reject directory changes while an install is actively running.
    monkeypatch.setattr(server_app.bootstrap_manager, "is_running", lambda: True)
    r_busy = client.put("/api/system/engine-env", json={"ai_root": str(tmp_path / "busy")})
    assert r_busy.status_code == 409
    monkeypatch.setattr(server_app.bootstrap_manager, "is_running", lambda: False)

    from bdf_studio.core import pronunciation
    from bdf_studio.engines.acestep import ACEStepEngine
    from bdf_studio.engines.soulx import SoulXSingerEngine

    soulx_eng = SoulXSingerEngine()
    acestep_eng = ACEStepEngine()
    unloaded: list[str] = []
    monkeypatch.setattr(soulx_eng._worker, "unload", lambda: (unloaded.append("soulx"), True)[1])
    monkeypatch.setattr(acestep_eng._worker, "unload", lambda: (unloaded.append("acestep"), True)[1])
    monkeypatch.setattr(server_app.render_service, "vocal_engine", soulx_eng)
    monkeypatch.setattr(server_app.render_service, "music_engine", acestep_eng)

    # Prime phoneset cache before switching ai_root.
    pronunciation.soulx_phoneset.cache_clear()
    _ = pronunciation.soulx_phoneset()
    assert pronunciation.soulx_phoneset.cache_info().currsize == 1

    new_root = tmp_path / "d_drive_ai"
    r_ok = client.put("/api/system/engine-env", json={"ai_root": str(new_root)})
    assert r_ok.status_code == 200
    assert "soulx" in unloaded
    assert "acestep" in unloaded
    assert soulx_eng.repo == (new_root / "external" / "SoulX-Singer").resolve()
    assert soulx_eng._worker.repo == soulx_eng.repo
    assert acestep_eng.repo == (new_root / "external" / "ACE-Step-1.5").resolve()
    assert acestep_eng._worker.repo == acestep_eng.repo
    assert pronunciation.soulx_phoneset.cache_info().currsize == 0


def test_diffsinger_worker_vram_protocol_recovery_and_nonblocking_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time
    from contextlib import nullcontext

    from bdf_studio.engines.diffsinger import DiffSingerEngine

    class _SpyVRAM:
        def __init__(self) -> None:
            self.calls: list[tuple[tuple, dict]] = []

        def register_eviction_hook(self, *_args, **_kwargs) -> None:
            pass

        def acquire(self, *args, **kwargs):
            self.calls.append((args, kwargs))
            return nullcontext()

    spy_vram = _SpyVRAM()
    eng = DiffSingerEngine(data_dir=tmp_path, vram=spy_vram)

    class _FakeWorker:
        def is_alive(self) -> bool:
            return False

        def synthesize(self, *_args, **_kwargs):
            return {
                "audio": np.zeros(16, dtype=np.float32),
                "sample_rate": 44100,
                "predicted_times": np.zeros(0, dtype=np.float32),
                "predicted_f0_hz": np.zeros(0, dtype=np.float32),
                "predicted_midi": np.zeros(0, dtype=np.float32),
            }

        def predict_pitch_and_duration(self, *_args, **_kwargs):
            return {"times": [], "f0_hz": [], "pitch_midi": []}

        def unload(self) -> int:
            return 0

    eng._worker = _FakeWorker()
    monkeypatch.setattr(eng, "_uses_worker_proxy", lambda: True)
    project = Project(title="t")
    track = Track(name="v", type="vocal", notes=[Note(lyric="a", start_ticks=0, duration_ticks=480, pitch=60)])
    eng.synthesize(project, track, tmp_path / "out.wav")
    eng.predict_pitch_and_duration(project, track)
    assert len(spy_vram.calls) == 2
    assert spy_vram.calls[0][0][0] == "diffsinger"

    # Protocol error from corrupted stdout must kill and reset the worker so the next request never desyncs.
    noisy_py = tmp_path / "noisy_worker.py"
    noisy_py.write_text(
        "import json, sys, time\n"
        "for raw in sys.stdin:\n"
        "    req = json.loads(raw)\n"
        "    cmd = req['cmd']\n"
        "    if cmd == 'noisy':\n"
        "        print('UNEXPECTED STDOUT NOISE', flush=True)\n"
        "        print(json.dumps({'ok': True, 'result': {'from': 'noisy'}}), flush=True)\n"
        "    elif cmd == 'status':\n"
        "        print(json.dumps({'ok': True, 'result': {'from': 'status'}}), flush=True)\n"
        "    elif cmd == 'slow':\n"
        "        time.sleep(0.4)\n"
        "        print(json.dumps({'ok': True, 'result': {'from': 'slow'}}), flush=True)\n"
        "    elif cmd == 'shutdown':\n"
        "        print(json.dumps({'ok': True, 'result': {}}), flush=True)\n"
        "        break\n",
        encoding="utf-8",
    )
    mgr = diffsinger_worker.DiffSingerWorkerManager(
        voicebanks_dir=tmp_path / "vbs",
        vocoders_dir=tmp_path / "vocs",
        idle_timeout_s=0,
    )

    def _spawn():
        proc = subprocess.Popen(
            [sys.executable, str(noisy_py)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        mgr._proc = proc
        return proc

    monkeypatch.setattr(mgr, "_spawn_locked", _spawn)
    with pytest.raises(diffsinger_worker.DiffSingerWorkerProtocolError):
        mgr.request({"cmd": "noisy"})
    assert mgr.is_alive() is False

    # Next request spawns a clean worker and gets its own reply, not the stale noisy reply.
    fresh = mgr.request({"cmd": "status"})
    assert fresh == {"from": "status"}
    assert mgr.status() == {"from": "status"}

    # While a long request holds _request_lock, status() returns cached status immediately without blocking.
    slow_done = threading.Event()

    def _run_slow() -> None:
        mgr.request({"cmd": "slow"})
        slow_done.set()

    t = threading.Thread(target=_run_slow, daemon=True)
    t.start()
    time.sleep(0.08)
    t0 = time.perf_counter()
    cached_st = mgr.status()
    elapsed = time.perf_counter() - t0
    assert cached_st == {"from": "status"}
    assert elapsed < 0.25
    slow_done.wait(timeout=3.0)
    mgr.unload()


def test_acestep_and_soulx_probe_cuda_sm_major_in_isolated_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_engine_env(monkeypatch)
    from bdf_studio.engines import acestep, soulx_worker

    monkeypatch.setattr(engine_env, "is_isolated_engine_python", lambda _d=None: True)
    calls = 0

    def _fake_run(cmd, **_kwargs):
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"major": 8, "rocm": False}) + "\n", stderr="")

    monkeypatch.setattr(engine_env.subprocess, "run", _fake_run)
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "torch", None)
        est = acestep.resolve_acestep_estimated_vram_gb("cuda")
        offload = acestep.resolve_acestep_offload_mode("cuda", available_gb=11.0)
        soulx_probe = soulx_worker._probe_cuda_sm_major("cuda")
    assert est == (acestep.ACESTEP_AMPERE_BF16_FULL_OFFLOAD_GB, acestep.ACESTEP_AUTO_NO_OFFLOAD_FREE_GB)
    assert offload == ("none", False, False)
    assert soulx_probe == (True, 8)
    assert calls == 1  # Cached across repeated probes

    engine_env.invalidate_engine_env_cache()
    assert engine_env.probe_torch_device_capability() == (8, False)
    assert calls == 2


def test_downloader_github_zip_uses_lazy_imported_httpx_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import types

    import bdf_studio.engines.downloader as dl

    seen: dict[str, object] = {}

    class _FakeResp:
        status_code = 404
        headers: dict[str, str] = {}

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _FakeClient:
        def __init__(self, *, follow_redirects: bool, timeout: object) -> None:
            seen["timeout"] = timeout

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def stream(self, _method: str, _url: str):
            return _FakeResp()

    fake_httpx = types.SimpleNamespace(
        Timeout=lambda connect, read=None: ("timeout", connect, read),
        Client=_FakeClient,
    )
    monkeypatch.setattr(dl, "httpx", None)
    monkeypatch.setitem(sys.modules, "httpx", fake_httpx)
    with pytest.raises(RuntimeError, match="Failed to download source archive"):
        dl._download_github_zip("https://github.com/example/repo.git", tmp_path / "repo")
    assert seen["timeout"] == ("timeout", 30.0, 120.0)


def test_install_status_and_sse_redact_paths_in_remote_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_engine_env(monkeypatch)
    data_dir = tmp_path / "secret_user_dir"
    monkeypatch.setattr(server_app, "DATA", data_dir)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.setattr(server_app, "is_remote_mode", lambda: True)
    monkeypatch.setattr(server_app, "_API_TOKEN_OVERRIDE", "remote-token")

    client = TestClient(server_app.app)
    res = client.get("/api/system/install/status", headers={"Authorization": "Bearer remote-token"})
    assert res.status_code == 200
    body = res.json()
    for field in ("ai_root", "engine_env_dir", "external_dir"):
        assert body[field] == "[redacted]"
    assert "secret_user_dir" not in json.dumps(body)

    # Also verify EventBus publish redacts paths when redact_remote_paths is active.
    published: list[tuple[str, dict]] = []

    class _Bus:
        def publish(self, event_type: str, payload: dict) -> None:
            published.append((event_type, payload))

    mgr = BootstrapInstallManager(
        engine_env.REPO_ROOT,
        _Bus(),
        data_dir=data_dir,
        redact_remote_paths=lambda: True,
    )
    mgr._publish(force=True)
    assert published and published[-1][0] == "system_install"
    assert published[-1][1]["ai_root"] == "[redacted]"


def test_bootstrap_manager_directml_targets_host_python_and_cancel_during_prep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    _clear_engine_env(monkeypatch)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BDF_STUDIO_RUNTIME_MODE", "bundled")

    # Seed an isolated python.exe so has_isolated_engine_dir() is True.
    iso_py = engine_env._python_exe_in_dir(engine_env.engine_env_dir(data_dir))
    iso_py.parent.mkdir(parents=True, exist_ok=True)
    iso_py.write_bytes(b"fake")

    mgr = BootstrapInstallManager(engine_env.REPO_ROOT, event_bus=None, data_dir=data_dir)
    cmd = mgr._default_command(
        profile="directml",
        use_china_mirror=False,
        install_deps=True,
        hf_endpoint="",
        pypi_mirror="",
    )
    assert cmd[0] == sys.executable
    assert "--ensure-ort-dml" in cmd

    # Cancel during ensure_engine_python_env() must prevent Popen from spawning a late installer.
    entered = threading.Event()
    release = threading.Event()
    spawned: list[list[str]] = []

    def _slow_ensure(*_args, **_kwargs):
        entered.set()
        release.wait(timeout=5.0)
        return iso_py

    def _spy_popen(popen_cmd, **_kwargs):
        cmd_list = [str(x) for x in popen_cmd]
        if any("bootstrap_models.py" in part for part in cmd_list):
            spawned.append(cmd_list)
            raise AssertionError("Popen must not be called for bootstrap_models.py after cancel during isolated env prep")
        return subprocess.CompletedProcess(cmd_list, 0)

    import bdf_studio.server.bootstrap_manager as bm_mod

    monkeypatch.setattr(bm_mod, "ensure_engine_python_env", _slow_ensure)
    monkeypatch.setattr(bm_mod, "probe_engine_env", lambda **_kw: {"torch": {"installed": False}})
    monkeypatch.setattr(bm_mod.subprocess, "Popen", _spy_popen)
    monkeypatch.setattr(bm_mod, "detect_primary_gpu", lambda: None)

    mgr2 = BootstrapInstallManager(engine_env.REPO_ROOT, event_bus=None, data_dir=data_dir)
    mgr2.start(profile="vocal", install_deps=True)
    assert entered.wait(timeout=3.0)
    with mgr2._lock:
        mgr2._cancel_requested = True
    release.set()
    if mgr2._thread is not None:
        mgr2._thread.join(timeout=3.0)
    assert spawned == []


def test_validate_ai_root_blocks_install_tree_and_copy_skips_host_shims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_engine_env(monkeypatch)
    fake_app = tmp_path / "BDF Studio"
    fake_repo = fake_app / "resources" / "runtime" / "app"
    monkeypatch.setattr(engine_env, "REPO_ROOT", fake_repo)
    monkeypatch.setenv("BDF_STUDIO_RUNTIME_MODE", "bundled")

    for forbidden in (
        fake_app / "my_ai",
        fake_app / "resources" / "my_ai",
        fake_app / "resources" / "runtime" / "my_ai",
    ):
        with pytest.raises(ValueError, match="installation or runtime"):
            engine_env._validate_ai_root_candidate(str(forbidden))

    allowed = tmp_path / "other_dir" / "ai"
    assert engine_env._validate_ai_root_candidate(str(allowed)) == allowed.resolve()

    # Copy interpreter skips dead host Scripts shims while keeping pip.
    fake_src = tmp_path / "base_py"
    (fake_src / "Lib" / "site-packages" / "pip").mkdir(parents=True)
    (fake_src / "Scripts").mkdir(parents=True)
    (fake_src / "Scripts" / "uvicorn.exe").write_bytes(b"shim")
    (fake_src / "Scripts" / "bdf-server.exe").write_bytes(b"shim")
    (fake_src / "Scripts" / "pip.exe").write_bytes(b"pip")
    (fake_src / "python.exe").write_bytes(b"py")

    dst = tmp_path / "dst_py"
    engine_env._copy_interpreter_tree(fake_src, dst)
    assert (dst / "Scripts" / "pip.exe").is_file()
    assert not (dst / "Scripts" / "uvicorn.exe").exists()
    assert not (dst / "Scripts" / "bdf-server.exe").exists()


def test_runtime_diagnostics_and_whisper_cuda_and_manifest_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_engine_env(monkeypatch)
    from bdf_studio.core import runtime_diagnostics as rd
    from bdf_studio.importers import audio as audio_imp

    # Explicit data_dir must flow into _inspect_torch_metadata and _missing_python_modules.
    data_a = tmp_path / "data_a"
    data_b = tmp_path / "data_b"
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_a))
    monkeypatch.setenv("BDF_STUDIO_RUNTIME_MODE", "bundled")
    seen_dirs: list[Path | None] = []

    def _fake_iso(data_dir=None):
        seen_dirs.append(Path(data_dir) if data_dir is not None else None)
        return True

    def _fake_probe(*, force=False, data_dir=None):
        return {
            "modules": {"demucs": True, "faster_whisper": False},
            "torch": {"installed": True, "version": "2.7.1+cu128", "cuda_version": "12.8", "hip_version": None},
            "onnxruntime": {"providers": ["CPUExecutionProvider"], "package_conflict": False},
            "ctranslate2_cuda_missing": [],
            "isolated": True,
            "abi_compatible": True,
            "needs_upgrade": False,
            "manifest": None,
        }

    monkeypatch.setattr(rd, "is_isolated_engine_python", _fake_iso)
    monkeypatch.setattr(rd, "probe_engine_env", _fake_probe)
    token = rd._ACTIVE_DIAGNOSTICS_DATA_DIR.set(data_b)
    try:
        t_meta = rd._inspect_torch_metadata()
        missing = rd._missing_python_modules(["demucs", "faster_whisper"])
    finally:
        rd._ACTIVE_DIAGNOSTICS_DATA_DIR.reset(token)
    assert t_meta["torch_version"] == "2.7.1+cu128"
    assert missing == ["faster_whisper"]
    assert seen_dirs == [data_b, data_b]

    # _whisper_cuda_would_be_used in isolated env requires an actual NVIDIA GPU.
    monkeypatch.setattr(engine_env, "is_isolated_engine_python", lambda _d=None: True)
    monkeypatch.setattr(
        engine_env,
        "probe_engine_env",
        lambda **_kw: {"modules": {"ctranslate2": True}, "ctranslate2_cuda_missing": []},
    )
    import bdf_studio.engines.vram as vram_mod

    monkeypatch.setattr(vram_mod, "query_cuda_visible_nvidia_gpu", lambda: None)
    assert audio_imp._whisper_cuda_would_be_used("auto") is False
    monkeypatch.setattr(vram_mod, "query_cuda_visible_nvidia_gpu", lambda: {"name": "RTX 4070"})
    assert audio_imp._whisper_cuda_would_be_used("auto") is True

    # Custom manifest filename is honored, and bootstrap_models does not write manifest when --install-deps is omitted.
    custom_manifest = engine_env.write_engine_manifest(
        tmp_path / "env_x",
        profile="vocal",
        gpu_backend="cuda",
        app_version="0.2.2",
        filename="custom_manifest.json",
    )
    assert custom_manifest.name == "custom_manifest.json"
    assert custom_manifest.is_file()

    import scripts.bootstrap_models as bm

    no_deps_manifest = tmp_path / "no_deps_env" / "bdf_engine_env.json"
    soulx_dir = tmp_path / "ext" / "SoulX-Singer"
    soulx_dir.mkdir(parents=True)
    monkeypatch.setattr(bm, "ensure_soulx_source", lambda _ext=None: soulx_dir)
    monkeypatch.setattr(bm, "apply_git_patch_stack", lambda *_a, **_kw: None)
    monkeypatch.setattr(bm, "download_hf", lambda *_a, **_kw: None)
    monkeypatch.setattr(bm, "_check_preflight_hardware_requirements", lambda *_a, **_kw: {})
    monkeypatch.setattr(bm.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bootstrap_models.py",
            "--profile",
            "vocal",
            "--external-dir",
            str(tmp_path / "ext"),
            "--manifest-path",
            str(no_deps_manifest),
        ],
    )
    assert bm.main() == 0
    assert not no_deps_manifest.exists()


def test_diffsinger_worker_main_redirects_stdout_to_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    import bdf_studio.engines.diffsinger as ds_mod

    class _NoisyEngine:
        def __init__(self, _lib, enable_worker_proxy=False) -> None:
            pass

        def status(self):
            print("NOISY LIBRARY LOG TO STDOUT")
            return {"active_provider": "CUDAExecutionProvider"}

        def shutdown(self) -> None:
            pass

    fake_stdin = io.StringIO(json.dumps({"cmd": "status"}) + "\n" + json.dumps({"cmd": "shutdown"}) + "\n")
    fake_stdout = io.StringIO()
    fake_stderr = io.StringIO()
    monkeypatch.setattr(ds_mod, "DiffSingerEngine", _NoisyEngine)
    monkeypatch.setattr(sys, "stdin", fake_stdin)
    monkeypatch.setattr(sys, "stdout", fake_stdout)
    monkeypatch.setattr(sys, "stderr", fake_stderr)

    rc = diffsinger_worker._worker_main()
    assert rc == 0
    lines = [json.loads(line) for line in fake_stdout.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0] == {"ok": True, "result": {"active_provider": "CUDAExecutionProvider"}}
    assert lines[1] == {"ok": True, "result": {"shutdown": True}}
    assert "NOISY LIBRARY LOG TO STDOUT" in fake_stderr.getvalue()


def test_windows_cleanup_ai_root_ps1_respects_custom_shared_dir_and_roots(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows PowerShell runtime test")
    script = engine_env.REPO_ROOT / "src-tauri" / "windows" / "cleanup-ai-root.ps1"

    # Case 1: Custom shared directory keeps user's unrelated subdirs inside envs/external/cache.
    data_dir = tmp_path / "data"
    custom_root = tmp_path / "shared_downloads"
    data_dir.mkdir(parents=True)
    (custom_root / "envs" / "py312").mkdir(parents=True)
    (custom_root / "envs" / "py312" / "python.exe").write_bytes(b"bdf")
    (custom_root / "envs" / "other_user_venv").mkdir(parents=True)
    (custom_root / "envs" / "other_user_venv" / "keep.txt").write_text("keep", encoding="utf-8")
    (custom_root / "external" / "SoulX-Singer").mkdir(parents=True)
    (custom_root / "external" / "SoulX-Singer" / "cli.py").write_text("bdf", encoding="utf-8")
    (custom_root / "external" / "my_other_project").mkdir(parents=True)
    (custom_root / "external" / "my_other_project" / "keep.txt").write_text("keep", encoding="utf-8")
    (custom_root / "cache" / "pip").mkdir(parents=True)
    (custom_root / "cache" / "pip" / "wheel.whl").write_bytes(b"bdf")
    (custom_root / "cache" / "unrelated_app").mkdir(parents=True)
    (custom_root / "cache" / "unrelated_app" / "keep.txt").write_text("keep", encoding="utf-8")
    (data_dir / "engine_settings.json").write_text(
        json.dumps({"ai_root": str(custom_root), "previous_ai_root": ""}),
        encoding="utf-8",
    )

    env = {"SystemRoot": r"C:\Windows", "BDF_STUDIO_DATA_DIR": str(data_dir)}
    chk = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Action", "check"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert chk.returncode == 10

    cln = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Action", "clean"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cln.returncode == 0
    assert not (custom_root / "envs" / "py312").exists()
    assert not (custom_root / "external" / "SoulX-Singer").exists()
    assert not (custom_root / "cache" / "pip").exists()
    assert (custom_root / "envs" / "other_user_venv" / "keep.txt").is_file()
    assert (custom_root / "external" / "my_other_project" / "keep.txt").is_file()
    assert (custom_root / "cache" / "unrelated_app" / "keep.txt").is_file()

    # Case 2: Drive root must be refused cleanly without touching anything.
    bad_env = {"SystemRoot": r"C:\Windows", "BDF_STUDIO_DATA_DIR": str(data_dir), "BDF_STUDIO_AI_ROOT": "C:\\"}
    chk_bad = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Action", "check"],
        env=bad_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert chk_bad.returncode == 0

