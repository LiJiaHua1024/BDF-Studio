import base64
import io
import json
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from bdf_studio.core import desktop_shortcut
from bdf_studio.core.desktop_logging import configure_desktop_logging, read_log_tail
from bdf_studio.core.desktop_shortcut import (
    build_shortcut_powershell,
    encode_powershell_command,
    install_desktop_shortcuts,
)
from bdf_studio.server import app as server_app

ROOT = Path(__file__).resolve().parent.parent


def test_desktop_logging_rotation_utf8_and_stdio_capture(tmp_path: Path):
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    log_path = tmp_path / "logs" / "bdf-studio.log"
    session = configure_desktop_logging(log_path, max_bytes=10000, backup_count=2)
    try:
        print("桌面启动初始化")
        logging.getLogger("bdf_studio.test").warning("第一条 UTF-8 日志")
        session.file_handler.doRollover()
        logging.getLogger("bdf_studio.test").error("轮换后的错误日志")
        print("未换行的尾部输出", end="")
    finally:
        session.close()

    assert sys.stdout is original_stdout
    assert sys.stderr is original_stderr
    assert log_path.exists()
    assert (tmp_path / "logs" / "bdf-studio.log.1").exists()
    first = (tmp_path / "logs" / "bdf-studio.log.1").read_text(encoding="utf-8")
    current = log_path.read_text(encoding="utf-8")
    assert "桌面启动初始化" in first
    assert "第一条 UTF-8 日志" in first
    assert "轮换后的错误日志" in current
    assert "未换行的尾部输出" in current


def test_desktop_logging_console_mode_mirrors_stdout_and_log_records(tmp_path: Path, monkeypatch):
    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    session = configure_desktop_logging(tmp_path / "logs" / "bdf-studio.log", console=True)
    try:
        print("控制台镜像输出")
        logging.getLogger("bdf_studio.test").warning("控制台警告")
    finally:
        session.close()

    assert "控制台镜像输出" in stdout.getvalue()
    assert "控制台镜像输出" in stderr.getvalue()
    assert "控制台警告" in stderr.getvalue()
    assert "控制台镜像输出" in (tmp_path / "logs" / "bdf-studio.log").read_text(encoding="utf-8")


def test_read_log_tail_truncates_without_losing_unicode(tmp_path: Path):
    log_path = tmp_path / "bdf-studio.log"
    log_path.write_text(("older-line\n" * 100) + "最新中文行\n", encoding="utf-8")
    result = read_log_tail(log_path, max_bytes=180)
    assert result["exists"] is True
    assert result["truncated"] is True
    assert "最新中文行" in result["content"]
    assert len(result["content"].encode("utf-8")) <= 180


def test_system_runtime_log_endpoint_and_open_directory(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "bdf-studio.log").write_text("runtime 中文日志\nsecond line\n", encoding="utf-8")
    monkeypatch.setattr(server_app, "DATA", data_dir)
    opened: list[Path] = []
    monkeypatch.setattr(server_app, "open_directory_in_file_manager", lambda path: opened.append(Path(path)))

    with TestClient(server_app.app) as client:
        response = client.get("/api/system/log")
        assert response.status_code == 200
        payload = response.json()
        assert payload["exists"] is True
        assert "runtime 中文日志" in payload["content"]
        assert payload["path"].endswith("bdf-studio.log")

        opened_response = client.post("/api/system/log/open-directory")
        assert opened_response.status_code == 200
        assert opened_response.json()["ok"] is True
    assert opened == [log_dir]


def test_system_open_log_directory_failure_is_actionable(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(server_app, "DATA", tmp_path / "data")

    def fail_open(_path):
        raise RuntimeError("file manager unavailable")

    monkeypatch.setattr(server_app, "open_directory_in_file_manager", fail_open)
    with TestClient(server_app.app) as client:
        response = client.post("/api/system/log/open-directory")
    assert response.status_code == 503
    assert "file manager unavailable" in response.text


def test_shortcut_plan_prefers_pythonw_and_dry_run(tmp_path: Path):
    python = tmp_path / "python.exe"
    pythonw = tmp_path / "pythonw.exe"
    python.write_bytes(b"python")
    pythonw.write_bytes(b"pythonw")
    result = install_desktop_shortcuts(
        working_directory=tmp_path,
        executable=python,
        host="127.0.0.1",
        port=8899,
        dry_run=True,
    )
    assert result["ok"] is True
    assert result["dry_run"] is True
    assert result["uses_pythonw"] is True
    assert result["target"] == str(pythonw)
    assert result["arguments"] == "-m bdf_studio.server.app --host 127.0.0.1 --port 8899 --open-browser"
    assert result["icon_exists"] is True
    assert {item["location"] for item in result["shortcuts"]} == {"desktop", "start_menu"}
    assert all(item["created"] is False for item in result["shortcuts"])


def test_shortcut_powershell_encoded_contract(tmp_path: Path):
    plan = desktop_shortcut.build_shortcut_plan(
        working_directory=r"C:\BDF Studio Source",
        executable=tmp_path / "pythonw.exe",
        host="127.0.0.1",
        port=8787,
    )
    script = build_shortcut_powershell(plan, desktop=True, start_menu=True)
    assert "New-Object -ComObject WScript.Shell" in script
    assert "$shortcut.TargetPath" in script
    assert "$shortcut.IconLocation" in script
    assert "GetFolderPath('Desktop')" in script
    assert "GetFolderPath('Programs')" in script
    assert "-m bdf_studio.server.app --host 127.0.0.1 --port 8787 --open-browser" in script
    encoded = encode_powershell_command(script)
    assert base64.b64decode(encoded).decode("utf-16le") == script


def test_shortcut_powershell_escapes_unicode_and_apostrophe_paths(tmp_path: Path):
    executable = tmp_path / "pythonw.exe"
    executable.write_bytes(b"pythonw")
    plan = desktop_shortcut.build_shortcut_plan(
        working_directory="C:\\用户\\BDF Studio's Studio",
        executable=executable,
        host="127.0.0.1",
        port=8787,
    )
    plan["working_directory"] = "C:\\用户\\BDF Studio's Studio"
    plan["target"] = "C:\\用户\\BDF Studio's Studio\\.venv\\Scripts\\pythonw.exe"
    script = build_shortcut_powershell(plan, desktop=True, start_menu=False)
    assert "BDF Studio''s Studio" in script
    assert "用户" in script
    assert base64.b64decode(encode_powershell_command(script)).decode("utf-16le") == script


def test_shortcut_install_invokes_encoded_powershell_and_parses_results(tmp_path: Path, monkeypatch):
    pythonw = tmp_path / "pythonw.exe"
    pythonw.write_bytes(b"pythonw")
    monkeypatch.setattr(desktop_shortcut, "is_windows", lambda: True)
    calls: list[list[str]] = []

    def runner(args, **_kwargs):
        calls.append(args)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps([{"location": "desktop", "path": r"C:\Users\User\Desktop\BDF Studio.lnk", "created": True}]),
            stderr="",
        )

    result = install_desktop_shortcuts(
        working_directory=tmp_path,
        executable=pythonw,
        runner=runner,
    )
    assert result["ok"] is True
    assert result["shortcuts"][0]["created"] is True
    assert calls
    assert calls[0][:5] == ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand"]
    decoded = base64.b64decode(calls[0][5]).decode("utf-16le")
    assert "WScript.Shell" in decoded
    assert str(pythonw) in decoded


def test_shortcut_install_fails_loudly_off_windows_without_dry_run(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(desktop_shortcut, "is_windows", lambda: False)

    def runner(*_args, **_kwargs):
        raise AssertionError("runner must not be called off Windows")

    with pytest.raises(RuntimeError, match="only run on Windows"):
        install_desktop_shortcuts(working_directory=tmp_path, runner=runner)


def test_shortcut_wrapper_cli_dry_run_outputs_json():
    completed = subprocess.run(
        [sys.executable, "scripts/install_desktop_shortcut.py", "--dry-run", "--no-start-menu"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert [item["location"] for item in payload["shortcuts"]] == ["desktop"]
    assert payload["icon_exists"] is True


def test_health_endpoint_reports_service_nonce_and_uses_vram_cache(monkeypatch):
    from fastapi.testclient import TestClient

    from bdf_studio.engines.vram import vram_manager
    from bdf_studio.server import app as server_app

    calls = {"count": 0}

    def fake_available_gb():
        calls["count"] += 1
        with vram_manager._lock:
            vram_manager._cached_available_gb = 8.5
            vram_manager._cached_available_at = __import__("time").monotonic()
        return 8.5

    monkeypatch.setenv("BDF_STUDIO_HEALTH_NONCE", "nonce-xyz-123")
    monkeypatch.setattr(vram_manager, "_cached_available_gb", None)
    monkeypatch.setattr(vram_manager, "_cached_available_at", 0.0)
    monkeypatch.setattr(vram_manager, "available_gb", fake_available_gb)

    client = TestClient(server_app.app)
    r1 = client.get("/api/health")
    r2 = client.get("/api/health")
    assert r1.status_code == 200 and r2.status_code == 200
    body = r1.json()
    assert body["ok"] is True
    assert body["service"] == "bdf-studio"
    assert body["health_nonce"] == "nonce-xyz-123"
    assert body["vram"]["available_gb"] == 8.5
    assert calls["count"] == 1, "second /api/health probe within TTL must reuse cached VRAM value"
