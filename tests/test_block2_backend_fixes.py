"""Regression tests for the block-2 backend, security, dependency and CI fixes."""
from __future__ import annotations

import errno
import importlib
import importlib.util
import io
import logging
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent


def _load_script_module(name: str, relative_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- 1. Media Bin managed-prefix display names ---------------------------------


def test_media_display_name_only_strips_system_managed_prefixes(tmp_path):
    from bdf_studio.core.media_library import media_display_name, media_entry

    assert media_display_name("upload_abcdef123456_seed_audio_8s.wav") == "seed_audio_8s.wav"
    assert media_display_name("clip_abcdef123456_my_song_v2.wav") == "my_song_v2.wav"
    assert media_display_name("clipproc_abcdef123456_warp.wav") == "warp.wav"
    assert media_display_name("abcdef1234_flash_sess_1.wav") == "sess_1.wav"
    assert media_display_name("seed_audio_8s.wav") == "seed_audio_8s.wav"
    assert media_display_name("my_song_v2.wav") == "my_song_v2.wav"

    for name in (
        "seed_audio_8s.wav",
        "my_song_v2.wav",
        "upload_abcdef123456_seed_audio_8s.wav",
    ):
        path = tmp_path / name
        sf.write(path, np.zeros(1200, dtype=np.float32), 24000)
        assert media_entry(path)["name"] == media_display_name(name)


def test_media_api_keeps_user_underscore_names_and_strips_managed_prefix(tmp_path, monkeypatch):
    import bdf_studio.server.app as app_module

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    names = (
        "seed_audio_8s.wav",
        "my_song_v2.wav",
        "upload_abcdef123456_seed_audio_8s.wav",
    )
    for name in names:
        sf.write(uploads / name, np.zeros(1200, dtype=np.float32), 24000)
    client = TestClient(app_module.app)
    rows = {row["file_name"]: row for row in client.get("/api/media").json()}
    assert rows["seed_audio_8s.wav"]["name"] == "seed_audio_8s.wav"
    assert rows["my_song_v2.wav"]["name"] == "my_song_v2.wav"
    assert rows["upload_abcdef123456_seed_audio_8s.wav"]["name"] == "seed_audio_8s.wav"


# --- 2. Installer URL port validation and cancel deadlock ----------------------


def test_validate_installer_url_rejects_non_443_port():
    from bdf_studio.server.bootstrap_manager import TRUSTED_HF_HOSTS, validate_installer_url

    with pytest.raises(ValueError, match="443"):
        validate_installer_url("https://huggingface.co:9999", allowed_hosts=TRUSTED_HF_HOSTS, label="hf_endpoint")
    with pytest.raises(ValueError, match="443"):
        validate_installer_url("https://huggingface.co:8443", allowed_hosts=TRUSTED_HF_HOSTS, label="hf_endpoint")
    assert validate_installer_url("https://huggingface.co", allowed_hosts=TRUSTED_HF_HOSTS, label="hf_endpoint") == "https://huggingface.co"
    assert validate_installer_url("https://huggingface.co:443", allowed_hosts=TRUSTED_HF_HOSTS, label="hf_endpoint") == "https://huggingface.co:443"


def test_bootstrap_cancel_detaches_stuck_reader_thread_and_allows_restart(tmp_path):
    from bdf_studio.engines.processes import terminate_process_tree
    from bdf_studio.server.bootstrap_manager import BootstrapInstallManager
    from bdf_studio.server.events import EventBus

    calls = {"n": 0}

    def builder(**_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            script = "import time; print('[BDF_STUDIO_STEP 1/2] slow', flush=True); time.sleep(30)"
        else:
            script = "print('[BDF_STUDIO_STEP 1/1] done', flush=True)"
        return [sys.executable, "-u", "-c", script]

    manager = BootstrapInstallManager(tmp_path, EventBus(), command_builder=builder)
    original_terminate = manager._terminate_process
    manager._terminate_process = lambda _proc: None  # simulate a descendant keeping pipes alive

    manager.start(profile="vocal", install_deps=False)
    deadline = time.time() + 5.0
    while manager._process is None and time.time() < deadline:
        time.sleep(0.02)
    proc = manager._process
    thread = manager._thread
    assert proc is not None and thread is not None
    thread.join = lambda timeout=None: None  # force the join-timeout fallback path

    try:
        cancelled = manager.cancel()
        assert cancelled["status"] == "cancelled"
        assert manager._thread is None

        restarted = manager.start(profile="vocal", install_deps=False)
        assert restarted["status"] == "running"
        deadline = time.time() + 5.0
        while time.time() < deadline and manager.status_dict()["status"] == "running":
            time.sleep(0.03)
        assert manager.status_dict()["status"] == "completed"
    finally:
        manager._terminate_process = original_terminate
        terminate_process_tree(proc)
        try:
            proc.stdout.close()
        except Exception:
            pass


# --- 3. Corrupt voice upload returns 4xx, storage faults stay 507 -------------


def _corrupt_audio_payloads() -> tuple[tuple[str, bytes], ...]:
    wav_buffer = io.BytesIO()
    sf.write(wav_buffer, np.zeros(44100, dtype=np.float32), 44100, format="WAV", subtype="PCM_16")
    truncated_wav = wav_buffer.getvalue()[:30]
    flac_buffer = io.BytesIO()
    t = np.arange(44100, dtype=np.float64) / 44100.0
    sf.write(flac_buffer, (0.3 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32), 44100, format="FLAC")
    corrupt_flac = bytearray(flac_buffer.getvalue())
    middle = len(corrupt_flac) // 2
    corrupt_flac[middle : middle + 20] = b"\xff" * 20
    return (
        ("truncated_header.wav", truncated_wav),
        ("garbage.wav", b"not audio at all"),
        ("corrupt.flac", bytes(corrupt_flac)),
    )


def test_create_voice_rejects_corrupt_audio_with_4xx_without_leaking_paths(tmp_path, monkeypatch):
    import bdf_studio.server.app as app_module
    from bdf_studio.core.voice_library import VoiceLibrary

    monkeypatch.setattr(app_module, "voice_library", VoiceLibrary(tmp_path / "voices"))
    client = TestClient(app_module.app, raise_server_exceptions=False)
    for name, payload in _corrupt_audio_payloads():
        response = client.post("/api/voices", files={"file": (name, payload, "audio/wav")})
        assert 400 <= response.status_code < 500, (name, response.text)
        assert "Traceback" not in response.text
        assert "C:\\" not in response.text and str(tmp_path) not in response.text

def test_create_voice_preserves_disk_full_507_sanitized(tmp_path, monkeypatch):
    import bdf_studio.server.app as app_module

    secret_path = str(tmp_path / "secret" / "voice.wav")

    def _boom(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device", secret_path)

    monkeypatch.setattr(app_module.voice_library, "create", _boom)
    client = TestClient(app_module.app, raise_server_exceptions=False)
    response = client.post("/api/voices", files={"file": ("ok.wav", b"RIFF0000WAVE", "audio/wav")})
    assert response.status_code == 507
    assert secret_path not in response.text
    assert "Traceback" not in response.text


# --- 4. Piper true-peak ceiling holds strictly after PCM_24 roundtrip ---------


def test_apply_true_peak_ceiling_holds_strict_ceiling_after_pcm24_roundtrip(tmp_path):
    from bdf_studio.core.audio import read_audio, true_peak_db
    from bdf_studio.engines.speech import apply_true_peak_ceiling

    sr = 48000
    t = np.arange(sr // 2, dtype=np.float64) / sr
    signals = {
        "sine.wav": np.sin(2 * np.pi * 997.0 * t),
        "quarter.wav": np.sin(2 * np.pi * (sr / 4.0) * t),
        "pulse.wav": np.where(np.arange(sr // 2) == 100, 1.0, 0.0),
    }
    for name, signal in signals.items():
        path = tmp_path / name
        sf.write(str(path), signal.astype(np.float32), sr, subtype="PCM_24")
        apply_true_peak_ceiling(path)
        audio, sample_rate = read_audio(path)
        measured = true_peak_db(audio, sample_rate)
        assert measured <= -1.0, (name, measured)


# --- 5. Flash loopback protection and stopped status --------------------------


def test_flash_rejects_non_loopback_by_default_and_allows_with_env(monkeypatch):
    from bdf_studio.engines import acemusic_flash as flash_mod

    monkeypatch.delenv("BDF_STUDIO_ALLOW_REMOTE_FLASH", raising=False)
    with pytest.raises(flash_mod.FlashRequestError):
        flash_mod.AceMusicFlashClient(base_url="https://flash.example.com")

    monkeypatch.setenv("BDF_STUDIO_ACEMUSIC_URL", "https://flash.example.com")
    client = flash_mod.AceMusicFlashClient()
    with pytest.raises(flash_mod.FlashRequestError):
        client.discover()

    monkeypatch.setenv("BDF_STUDIO_ALLOW_REMOTE_FLASH", "1")
    allowed = flash_mod.AceMusicFlashClient(base_url="https://flash.example.com")
    assert allowed._explicit_base_url == "https://flash.example.com"

    class _IdentityClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(flash_mod, "_is_acemusic_identity", lambda *_a, **_k: {"service": "acemusic"})
    monkeypatch.setattr(flash_mod, "_http_client", lambda *_a, **_k: _IdentityClient())
    assert client.discover() == "https://flash.example.com"


def test_flash_wait_and_download_treats_stopped_as_cancelled_not_success(tmp_path, monkeypatch):
    from bdf_studio.engines import acemusic_flash as flash_mod

    client = flash_mod.AceMusicFlashClient(base_url="http://127.0.0.1:23765")
    monkeypatch.setattr(client, "discover", lambda force=False: "http://127.0.0.1:23765")
    monkeypatch.setattr(client, "poll_events", lambda sid, since=0: {"status": "stopped", "events": []})
    downloads = []
    monkeypatch.setattr(client, "download_audio", lambda *args, **kwargs: downloads.append(args) or tmp_path / "x.wav")
    with pytest.raises(flash_mod.JobCancelled):
        client.wait_and_download("sess_stopped", tmp_path / "out.wav", timeout_s=1.0, poll_interval_s=0.01)
    assert downloads == []


# --- 6. Catalog install error status redaction --------------------------------


def test_catalog_install_error_status_is_redacted_and_full_error_is_logged(tmp_path, caplog):
    from bdf_studio.core.open_catalog import SOUNDFONT_CATALOG, CatalogInstaller

    def _fail(*_args, **_kwargs):
        raise RuntimeError(
            "Traceback (most recent call last):\n"
            '  File "C:\\Users\\secret\\project\\app.py", line 12, in run\n'
            '    raise RuntimeError("boom")\n'
            "RuntimeError: download failed for C:\\Users\\secret\\project\\cache\\item.bin at /home/secret/cache/item.bin"
        )

    installer = CatalogInstaller(tmp_path / "data", downloader=_fail)
    item_id = SOUNDFONT_CATALOG[0].id
    with caplog.at_level(logging.ERROR, logger="bdf_studio.core.open_catalog"):
        with pytest.raises(RuntimeError):
            installer.install_item(item_id)
    status = installer._status_for(item_id)
    for field in ("message", "error"):
        text = status[field]
        assert text
        assert "Traceback" not in text
        assert "C:\\" not in text and "C:/" not in text
        assert "secret" not in text.lower()
        assert "/home/" not in text
    assert any("Catalog install failed" in record.getMessage() for record in caplog.records)


# --- 7. Worker stderr summary redaction ---------------------------------------


class _EmptyReplyProc:
    def __init__(self):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO("")
        self.stderr = None

    def poll(self):
        return 0


@pytest.mark.parametrize(
    ("module_name", "class_name"),
    [
        ("bdf_studio.engines.soulx_worker", "SoulXWorkerManager"),
        ("bdf_studio.engines.acestep_worker", "AceStepWorkerManager"),
    ],
)
def test_worker_crash_error_summary_redacts_stderr_traceback_and_paths(
    tmp_path, caplog, module_name, class_name
):
    module = importlib.import_module(module_name)
    manager = getattr(module, class_name)(tmp_path / "repo", device="cpu", idle_timeout_s=0.0)
    fake_proc = _EmptyReplyProc()
    manager._ensure_process = lambda: fake_proc
    raw_stderr = (
        "Traceback (most recent call last):\n"
        '  File "C:\\Users\\Alice\\secret\\worker.py", line 42, in run\n'
        "    raise ImportError('boom')\n"
        "ImportError: boom at C:\\Users\\Alice\\secret\\model.pt and /home/alice/secret/model.pt\n"
    )
    manager._stderr_tail = deque(raw_stderr.splitlines(), maxlen=200)
    manager._stderr_thread = None
    with caplog.at_level(logging.ERROR, logger=module.__name__):
        with pytest.raises(RuntimeError) as exc_info:
            manager.request({"op": "render_score", "device": "cpu"})
    message = str(exc_info.value)
    assert "Traceback" not in message
    assert 'File "' not in message
    assert "C:\\" not in message and "C:/" not in message
    assert "/home/" not in message
    assert "Alice" not in message and "alice" not in message
    assert "ImportError" in message
    assert any("Traceback (most recent call last)" in record.getMessage() for record in caplog.records)


# --- 8. MCP transport security wildcard port removal -------------------------


def test_mcp_transport_security_has_no_wildcard_port_hosts():
    pytest.importorskip("mcp")
    from mcp.server.transport_security import TransportSecurityMiddleware

    from bdf_studio import mcp_server

    sec = mcp_server.build_transport_security_settings(host="192.168.1.50", port=9001)
    assert not any(":*" in host for host in sec.allowed_hosts)
    assert not any(":*" in origin for origin in sec.allowed_origins)
    assert "192.168.1.50" in sec.allowed_hosts
    assert "192.168.1.50:9001" in sec.allowed_hosts
    middleware = TransportSecurityMiddleware(sec)
    assert middleware._validate_host("192.168.1.50:9001") is True
    assert middleware._validate_host("192.168.1.50:9999") is False


# --- 9. Bootstrap pip/uv fallback and idempotent patch recovery ----------------


def test_bootstrap_pip_command_falls_back_to_uv_when_pip_missing(monkeypatch):
    bootstrap = _load_script_module("bootstrap_models_block2", "scripts/bootstrap_models.py")
    monkeypatch.setattr(bootstrap, "_python_has_pip", lambda: True)
    monkeypatch.setattr(bootstrap, "_find_uv", lambda: "/usr/bin/uv")
    assert bootstrap.build_pip_command("install", "pkg", "-i", "https://mirror") == [
        sys.executable,
        "-m",
        "pip",
        "install",
        "pkg",
        "-i",
        "https://mirror",
    ]
    assert bootstrap.build_pip_command("uninstall", "a", "b") == [
        sys.executable,
        "-m",
        "pip",
        "uninstall",
        "-y",
        "a",
        "b",
    ]

    monkeypatch.setattr(bootstrap, "_python_has_pip", lambda: False)
    assert bootstrap.build_pip_command("install", "pkg", "-i", "https://mirror") == [
        "/usr/bin/uv",
        "pip",
        "install",
        "--python",
        sys.executable,
        "pkg",
        "-i",
        "https://mirror",
    ]
    assert bootstrap.build_pip_command("uninstall", "a", "b") == [
        "/usr/bin/uv",
        "pip",
        "uninstall",
        "--python",
        sys.executable,
        "a",
        "b",
    ]

    captured: list[list[str]] = []
    monkeypatch.setattr(bootstrap, "run", lambda cmd, **_kwargs: captured.append(list(cmd)))
    monkeypatch.setattr(bootstrap, "_windows_msvc_env", lambda: None)
    bootstrap.pip_install_packages(["diskcache"], mirror="https://mirror")
    assert captured[-1][:5] == ["/usr/bin/uv", "pip", "install", "--python", sys.executable]
    bootstrap.pip_uninstall_packages(["onnxruntime"])
    assert captured[-1][:5] == ["/usr/bin/uv", "pip", "uninstall", "--python", sys.executable]

    monkeypatch.setattr(bootstrap, "_find_uv", lambda: None)
    with pytest.raises(RuntimeError, match="Neither pip nor uv"):
        bootstrap.build_pip_command("install", "pkg")


def test_bootstrap_git_patch_stack_resets_only_target_and_is_idempotent(tmp_path):
    bootstrap = _load_script_module("bootstrap_models_block2_patch", "scripts/bootstrap_models.py")
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    target = repo / "pkg" / "module.py"
    target.write_text("line1\nold_a\nline3\n", encoding="utf-8")
    other = repo / "other.txt"
    other.write_text("keep me\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "upstream"], cwd=repo, check=True)

    target.write_text("line1\nlegacy_a\nline3\n", encoding="utf-8")
    other.write_text("local tracked edit\n", encoding="utf-8")
    untracked = repo / "untracked.txt"
    untracked.write_text("must survive\n", encoding="utf-8")
    patch_file = tmp_path / "compat.patch"
    patch_file.write_text(
        "--- a/pkg/module.py\n"
        "+++ b/pkg/module.py\n"
        "@@ -1,3 +1,4 @@\n"
        " line1\n"
        "-old_a\n"
        "+new_a1\n"
        "+new_a2\n"
        " line3\n",
        encoding="utf-8",
    )

    bootstrap.apply_git_patch_stack(repo, [patch_file])
    assert target.read_text(encoding="utf-8") == "line1\nnew_a1\nnew_a2\nline3\n"
    assert other.read_text(encoding="utf-8") == "local tracked edit\n"
    assert untracked.read_text(encoding="utf-8") == "must survive\n"

    first = target.read_text(encoding="utf-8")
    bootstrap.apply_git_patch_stack(repo, [patch_file])
    assert target.read_text(encoding="utf-8") == first
    assert untracked.read_text(encoding="utf-8") == "must survive\n"


def test_local_soulx_lyric_transcription_uses_bdf_studio_whisper_prefix():
    path = ROOT / "external" / "SoulX-Singer" / "preprocess" / "tools" / "lyric_transcription.py"
    if not path.is_file():
        pytest.skip("external SoulX-Singer checkout is not present")
    text = path.read_text(encoding="utf-8")
    assert "BDF_STUDIO_WHISPER_MODEL" in text
    assert "BDF_STUDIO_WHISPER_DEVICE" in text
    assert "BDF_STUDIO_WHISPER_COMPUTE_TYPE" in text
    assert "OPEN" + "ACE_WHISPER_" not in text


# --- 10. E2E shard coverage of non-*_e2e browser/MV modules -------------------


def test_e2e_shard_selection_covers_extra_browser_modules_without_duplicates(tmp_path):
    shard_mod = _load_script_module("run_e2e_shard_block2", "scripts/run_e2e_shard.py")
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    for index in range(3):
        (tests_dir / f"test_dummy{index}_e2e.py").write_text("", encoding="utf-8")
    assert len(shard_mod.EXTRA_E2E_TEST_MODULES) == 11
    for name in shard_mod.EXTRA_E2E_TEST_MODULES:
        (tests_dir / name).write_text("", encoding="utf-8")

    expected = {path.name for path in tests_dir.iterdir()}
    seen: list[str] = []
    for shard in range(5):
        seen.extend(path.name for path in shard_mod.select_shard_files(tests_dir, shard, 5))
    assert len(seen) == len(set(seen))
    assert set(seen) == expected
    for name in shard_mod.EXTRA_E2E_TEST_MODULES:
        assert seen.count(name) == 1

    repo_seen: list[str] = []
    for shard in range(5):
        repo_seen.extend(path.name for path in shard_mod.select_shard_files(ROOT / "tests", shard, 5))
    assert len(repo_seen) == len(set(repo_seen))
    assert set(shard_mod.EXTRA_E2E_TEST_MODULES).issubset(set(repo_seen))


def test_ci_workflow_yaml_is_valid():
    import yaml

    payload = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert "jobs" in payload
    assert "e2e-full" in payload["jobs"]


def test_server_installs_fixed_prewarmed_default_io_executor(tmp_path, monkeypatch):
    import asyncio
    import threading

    from bdf_studio.server import app as app_module

    async def scenario():
        loop = asyncio.get_running_loop()
        await app_module._install_bounded_io_executor()
        executor = loop._default_executor  # type: ignore[attr-defined]
        assert executor is not None
        assert executor._max_workers == app_module._DEFAULT_IO_EXECUTOR_MAX_WORKERS == 8
        assert len(executor._threads) == app_module._DEFAULT_IO_EXECUTOR_MAX_WORKERS
        names = [thread.name for thread in threading.enumerate()]
        assert sum(1 for name in names if name.startswith("bdf-studio-io")) == app_module._DEFAULT_IO_EXECUTOR_MAX_WORKERS
        # A new to_thread submission must reuse the fixed pool instead of spawning extra threads.
        before = len(executor._threads)
        results = await asyncio.gather(*(asyncio.to_thread(lambda i=i: i * 2) for i in range(12)))
        assert results == [i * 2 for i in range(12)]
        assert len(executor._threads) == before
        app_module._shutdown_bounded_io_executor()

    asyncio.run(scenario())


def test_superseded_freeze_wav_cleanup_is_deferred_and_undo_safe(tmp_path, monkeypatch):
    from bdf_studio.server import app as app_module

    projects = tmp_path / "projects"
    uploads = tmp_path / "uploads"
    projects.mkdir()
    uploads.mkdir()
    monkeypatch.setattr(app_module, "PROJECTS", projects)
    with app_module._deferred_generated_wav_lock:
        app_module._deferred_generated_wav_cleanup.clear()

    first = uploads / "freeze-track_first.wav"
    first.write_bytes(b"RIFF")
    app_module._defer_superseded_generated_wav(first)
    assert first.exists()  # still served while the undo grace window is open
    app_module._flush_deferred_generated_wav_cleanup(now=time.time() + app_module._DEFERRED_GENERATED_WAV_TTL_SECONDS + 1)
    assert not first.exists()
    assert str(first) not in app_module._deferred_generated_wav_cleanup

    # Undo restored a frozen state saved to disk: the file is still referenced, so cleanup must keep it.
    second = uploads / "freeze-track_second.wav"
    second.write_bytes(b"RIFF")
    project_file = projects / "project_x.bdfproj"
    project_file.write_text('{"tracks": [{"frozen": {"audio_path": "' + str(second).replace("\\", "\\\\") + '"}}]}', encoding="utf-8")
    app_module._defer_superseded_generated_wav(second)
    app_module._flush_deferred_generated_wav_cleanup(now=time.time() + app_module._DEFERRED_GENERATED_WAV_TTL_SECONDS + 5)
    assert second.exists()
    project_file.unlink()
    app_module._flush_deferred_generated_wav_cleanup(now=time.time() + app_module._DEFERRED_GENERATED_WAV_TTL_SECONDS + 10)
    assert not second.exists()
    with app_module._deferred_generated_wav_lock:
        app_module._deferred_generated_wav_cleanup.clear()
