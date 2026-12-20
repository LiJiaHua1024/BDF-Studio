import ast
import importlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def _python_sources():
    for base in (ROOT / "bdf_studio", ROOT / "scripts"):
        yield from sorted(base.rglob("*.py"))


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (
            isinstance(body, list)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            ids.add(id(body[0].value))
    return ids


def test_no_top_level_posix_only_imports():
    posix_modules = {"fcntl", "termios", "tty", "pty", "pwd", "grp", "resource", "posix", "syslog", "curses"}
    offenders: list[tuple[str, int, str]] = []
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if alias.name.split(".")[0] in posix_modules:
                        offenders.append((str(path.relative_to(ROOT)), stmt.lineno, alias.name))
            elif isinstance(stmt, ast.ImportFrom) and stmt.module:
                if stmt.module.split(".")[0] in posix_modules:
                    offenders.append((str(path.relative_to(ROOT)), stmt.lineno, stmt.module))
    assert not offenders, f"Found top-level POSIX-only imports: {offenders}"


def test_all_subprocess_text_calls_specify_utf8_encoding():
    offenders: list[tuple[str, int, str]] = []
    target_names = {"run", "Popen", "check_output", "check_call", "run_cancellable"}
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
            if name not in target_names:
                continue
            kw = {item.arg: item.value for item in node.keywords if item.arg}
            text_mode = any(
                key in kw and isinstance(kw[key], ast.Constant) and kw[key].value is True
                for key in ("text", "universal_newlines")
            )
            if not text_mode:
                continue
            encoding = kw.get("encoding")
            if not isinstance(encoding, ast.Constant) or str(encoding.value).lower() != "utf-8":
                offenders.append((str(path.relative_to(ROOT)), node.lineno, name))
    assert not offenders, f"Subprocess text-mode calls missing encoding='utf-8': {offenders}"


def test_all_read_write_text_calls_specify_utf8_encoding():
    offenders: list[tuple[str, int, str]] = []
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in {"read_text", "write_text"}:
                continue
            kw = {item.arg: item.value for item in node.keywords if item.arg}
            encoding = kw.get("encoding")
            if not isinstance(encoding, ast.Constant) or str(encoding.value).lower() != "utf-8":
                offenders.append((str(path.relative_to(ROOT)), node.lineno, node.func.attr))
    assert not offenders, f"Path read_text/write_text calls missing encoding='utf-8': {offenders}"


def test_no_hardcoded_tmp_or_bash_curl_in_python_sources():
    offenders: list[tuple[str, int, str]] = []
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        doc_ids = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
                if "/tmp" in node.value or "curl " in node.value:
                    offenders.append((str(path.relative_to(ROOT)), node.lineno, node.value))
    assert not offenders, f"Found hardcoded /tmp or bash curl literal: {offenders}"


def test_cpu_mixer_dependencies_are_in_base_package():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    project_section = pyproject.split("[project]", 1)[1].split("[project.optional-dependencies]", 1)[0]
    dependencies = project_section.split("dependencies = [", 1)[1].split("\n]", 1)[0]
    assert '"scipy>=1.10"' in dependencies
    assert '"numba>=0.58"' in dependencies


def test_tests_do_not_hardcode_linux_workspace_paths():
    offenders: list[tuple[str, int, str]] = []
    for path in sorted((ROOT / "tests").rglob("*.py")):
        if path.name == "test_windows_portability.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if "/home/ubuntu/repos" in node.value or "/.venv/bin/python" in node.value:
                    offenders.append((str(path.relative_to(ROOT)), node.lineno, node.value))
    assert not offenders, f"Found Linux workspace hardcoded paths in tests: {offenders}"


def test_audio_file_imports_works_without_fcntl_and_uses_msvcrt(tmp_path: Path, monkeypatch):
    import bdf_studio.core.audio_file_imports as afi

    monkeypatch.setitem(sys.modules, "fcntl", None)
    reloaded = importlib.reload(afi)
    assert reloaded.validate_audio_import_filename(r"C:\Users\Alice\song.wav") == "song.wav"

    calls: list[tuple[int, int]] = []
    attempts = {"count": 0}

    def fake_locking(fd, mode, nbytes):
        calls.append((mode, nbytes))
        if mode == 6 and attempts["count"] == 0:
            attempts["count"] += 1
            raise OSError("transient Windows byte-range contention")

    fake_msvcrt = SimpleNamespace(LK_NBLCK=6, LK_UNLCK=0, locking=fake_locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr("bdf_studio.core.platform_utils.is_windows", lambda: True)
    monkeypatch.setattr("bdf_studio.core.platform_utils.time.sleep", lambda _s: None)

    from bdf_studio.core.platform_utils import exclusive_file_lock

    lock_file = tmp_path / "cache" / "lifecycle.lock"
    with exclusive_file_lock(lock_file):
        assert lock_file.exists()

    assert calls == [(6, 1), (6, 1), (0, 1)]

    # Restore clean module state after monkeypatches revert cleanly
    monkeypatch.undo()
    importlib.reload(afi)


def test_atomic_replace_retries_transient_permission_error(tmp_path: Path, monkeypatch):
    from bdf_studio.core.platform_utils import atomic_replace

    src = tmp_path / "src.tmp"
    dst = tmp_path / "dst.json"
    src.write_text("hello", encoding="utf-8")

    real_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(a, b):
        if attempts["count"] < 2:
            attempts["count"] += 1
            raise PermissionError(32, "WinError 32 sharing violation")
        return real_replace(a, b)

    monkeypatch.setattr("bdf_studio.core.platform_utils.os.replace", flaky_replace)
    monkeypatch.setattr("bdf_studio.core.platform_utils.time.sleep", lambda _s: None)

    atomic_replace(src, dst)
    assert attempts["count"] >= 1
    assert dst.read_text(encoding="utf-8") == "hello"
    assert not src.exists()
    assert not list(tmp_path.glob("*.old"))


def test_atomic_replace_windows_rename_fallback_for_open_destination(tmp_path: Path, monkeypatch):
    """When the destination stays open (os.replace permanently blocked), the Windows
    rename-aside fallback must still complete the atomic save with correct content."""
    from bdf_studio.core.platform_utils import atomic_replace, is_windows

    src = tmp_path / "src.tmp"
    dst = tmp_path / "dst.json"
    dst.write_text("old", encoding="utf-8")
    src.write_text("new", encoding="utf-8")

    def blocked_replace(a, b):
        raise PermissionError(5, "WinError 5 Access is denied")

    monkeypatch.setattr("bdf_studio.core.platform_utils.os.replace", blocked_replace)
    monkeypatch.setattr("bdf_studio.core.platform_utils.time.sleep", lambda _s: None)

    if is_windows():
        atomic_replace(src, dst)
        assert dst.read_text(encoding="utf-8") == "new"
        assert not src.exists()
        assert not list(tmp_path.glob("*.old"))
    else:
        import pytest

        with pytest.raises(PermissionError):
            atomic_replace(src, dst)


def test_sanitize_filename_component_handles_windows_hazards():
    from bdf_studio.core.platform_utils import sanitize_filename_component

    assert sanitize_filename_component(r"C:\Users\张三\你好世界.wav", preserve_spaces=True) == "你好世界.wav"
    assert sanitize_filename_component("CON.wav", preserve_spaces=True) == "_CON.wav"
    assert sanitize_filename_component("nul", preserve_spaces=True) == "_nul"
    assert sanitize_filename_component("COM1.mp3") == "_COM1.mp3"
    assert sanitize_filename_component("LPT9.txt") == "_LPT9.txt"
    assert sanitize_filename_component('bad:name<with>?*"chars|.wav', preserve_spaces=True) == "bad_name_with____chars_.wav"
    assert sanitize_filename_component("trailing...  ", fallback="openace") == "trailing"
    assert sanitize_filename_component("...", fallback="openace") == "openace"
    assert sanitize_filename_component("my song.mp4", preserve_spaces=False) == "my_song.mp4"
    assert sanitize_filename_component("my song.mp4", preserve_spaces=True) == "my song.mp4"


def test_templates_detects_and_rewrites_windows_absolute_paths():
    from bdf_studio.core.platform_utils import is_absolute_filesystem_path
    from bdf_studio.core.templates import _safe_filename

    assert is_absolute_filesystem_path(r"C:\Users\Alice\vocal.wav")
    assert is_absolute_filesystem_path("D:/Audio/bgm.wav")
    assert is_absolute_filesystem_path(r"\\server\share\stem.wav")
    assert is_absolute_filesystem_path("/home/alice/vocal.wav")

    assert not is_absolute_filesystem_path("")
    assert not is_absolute_filesystem_path("C:relative.wav")
    assert not is_absolute_filesystem_path("relative/vocal.wav")
    assert not is_absolute_filesystem_path("https://example.com/audio.wav")
    assert not is_absolute_filesystem_path("C:\\bad\npath.wav")

    assert _safe_filename(r"C:\bad:path\CON.wav") == "_CON.wav"


def test_ffmpeg_filter_path_escapes_windows_drive_and_apostrophe():
    from bdf_studio.core.platform_utils import ffmpeg_filter_path

    assert ffmpeg_filter_path(r"C:\Users\O'Connor\song.ass") == "C" + "\\" * 2 + ":/Users/O" + "\\" * 3 + "'Connor/song.ass"
    assert ffmpeg_filter_path("/tmp/demo/lyrics.ass") == "/tmp/demo/lyrics.ass"


def test_default_karaoke_font_family_switches_per_os(monkeypatch):
    from bdf_studio.core import platform_utils

    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)
    assert platform_utils.default_karaoke_font_family() == "Microsoft YaHei"

    monkeypatch.setattr(platform_utils, "is_windows", lambda: False)
    monkeypatch.setattr(platform_utils.sys, "platform", "linux")
    assert platform_utils.default_karaoke_font_family() == "Noto Sans CJK SC"


def test_terminate_process_tree_uses_taskkill_on_windows(monkeypatch):
    from bdf_studio.engines import processes

    monkeypatch.setattr(processes, "is_windows", lambda: True)
    fake_proc = Mock()
    fake_proc.pid = 4321
    fake_proc.poll.side_effect = [None, 0]

    with patch.object(processes.subprocess, "run") as run_mock:
        processes.terminate_process_tree(fake_proc)

    run_mock.assert_called_once()
    assert run_mock.call_args.args[0] == ["taskkill", "/PID", "4321", "/T", "/F"]
    fake_proc.terminate.assert_not_called()

    # Fallback when taskkill is unavailable
    fallback_proc = Mock()
    fallback_proc.pid = 9876
    fallback_proc.poll.side_effect = [None, None]
    with patch.object(processes.subprocess, "run", side_effect=FileNotFoundError):
        processes.terminate_process_tree(fallback_proc)
    fallback_proc.terminate.assert_called_once()


def test_preload_ctranslate2_cuda_libraries_windows_dll_dirs(tmp_path: Path, monkeypatch):
    import bdf_studio.importers.audio as audio_importer

    site_pkg = tmp_path / "site-packages"
    ct_pkg = site_pkg / "ctranslate2"
    ct_pkg.mkdir(parents=True)
    ct_init = ct_pkg / "__init__.py"
    ct_init.write_text("", encoding="utf-8")

    expected_dirs = [
        site_pkg / "nvidia" / "cuda_runtime" / "bin",
        site_pkg / "nvidia" / "cublas" / "bin",
        site_pkg / "nvidia" / "cudnn" / "bin",
        site_pkg / "torch" / "lib",
    ]
    for directory in expected_dirs:
        directory.mkdir(parents=True)

    registered: list[str] = []
    monkeypatch.setattr(audio_importer, "is_windows", lambda: True)
    monkeypatch.setattr(audio_importer.os, "add_dll_directory", lambda path: registered.append(path) or f"handle:{path}", raising=False)
    monkeypatch.setattr(audio_importer, "_WINDOWS_DLL_DIR_HANDLES", [])
    monkeypatch.setenv("PATH", "")
    monkeypatch.setitem(sys.modules, "ctranslate2", SimpleNamespace(__file__=str(ct_init)))

    audio_importer.preload_ctranslate2_cuda_libraries()

    assert set(registered) == {str(directory) for directory in expected_dirs}
    assert len(audio_importer._WINDOWS_DLL_DIR_HANDLES) == len(expected_dirs)
    for directory in expected_dirs:
        assert str(directory) in os.environ["PATH"]


def test_midi_ddsp_resolves_windows_scripts_exe(tmp_path: Path, monkeypatch):
    import bdf_studio.engines.midi_ddsp as midi_ddsp_mod

    scripts_dir = tmp_path / "engines" / "midi-ddsp-venv" / "Scripts"
    scripts_dir.mkdir(parents=True)
    exe_path = scripts_dir / "midi_ddsp_synthesize.exe"
    py_path = scripts_dir / "python.exe"
    exe_path.write_text("", encoding="utf-8")
    py_path.write_text("", encoding="utf-8")

    monkeypatch.setattr(midi_ddsp_mod, "is_windows", lambda: True)
    monkeypatch.setattr(midi_ddsp_mod, "_repo_root", lambda: tmp_path)
    monkeypatch.delenv("BDF_STUDIO_MIDI_DDSP_EXECUTABLE", raising=False)
    monkeypatch.delenv("BDF_STUDIO_MIDI_DDSP_EXECUTABLE", raising=False)

    engine = midi_ddsp_mod.MidiDDSPEngine()
    assert engine.executable == str(exe_path)
    assert Path(str(engine.executable)).stem.lower() == "midi_ddsp_synthesize"
    assert Path(str(engine.executable)).with_name("python.exe").exists()


def test_bootstrap_skips_flash_attn_on_windows_even_ampere_plus(tmp_path: Path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("bootstrap_models_win", ROOT / "scripts" / "bootstrap_models.py")
    assert spec is not None and spec.loader is not None
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)

    req = tmp_path / "requirements.txt"
    req.write_text("torch\nflash-attn>=2.5\nnumpy\n", encoding="utf-8")

    monkeypatch.setattr(bootstrap, "is_windows", lambda: True)
    monkeypatch.setattr(bootstrap.tempfile, "gettempdir", lambda: str(tmp_path))
    with patch.object(bootstrap, "_cuda_compute_capability", return_value=(8, 9)):
        filtered = bootstrap._requirements_for_local_hardware(req)

    assert filtered != req
    assert "flash-attn" not in filtered.read_text(encoding="utf-8")
    assert "numpy" in filtered.read_text(encoding="utf-8")


def test_bootstrap_apply_git_patch_falls_back_to_ignore_whitespace_for_crlf(tmp_path: Path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("bootstrap_models_patch", ROOT / "scripts" / "bootstrap_models.py")
    assert spec is not None and spec.loader is not None
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)

    calls: list[list[str]] = []

    def fake_sub_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:3] == ["git", "apply", "--check"] and "--ignore-space-change" not in cmd:
            return SimpleNamespace(returncode=1, stderr="trailing whitespace mismatch", stdout="")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    applied: list[list[str]] = []
    with patch.object(bootstrap.subprocess, "run", side_effect=fake_sub_run), patch.object(
        bootstrap, "run", side_effect=lambda cmd, **kwargs: applied.append(cmd)
    ):
        bootstrap.apply_git_patch(tmp_path, tmp_path / "demo.patch")

    assert any("--ignore-space-change" in cmd for cmd in applied)


def test_bootstrap_windows_cuda_torch_detection(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("bootstrap_models_torch", ROOT / "scripts" / "bootstrap_models.py")
    assert spec is not None and spec.loader is not None
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)

    monkeypatch.setattr(bootstrap, "is_windows", lambda: True)
    monkeypatch.setattr(bootstrap, "find_nvidia_smi", lambda: r"C:\Windows\System32\nvidia-smi.exe")

    # (a) CPU-only torch already installed -> uninstall CPU wheels before installing CUDA wheels
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)))
    installed: list[list[str]] = []
    with patch.object(bootstrap, "run", side_effect=lambda cmd, **kwargs: installed.append(cmd)):
        assert bootstrap._ensure_windows_cuda_torch("https://download.pytorch.org/whl/cu128") is True
    assert installed == [
        [sys.executable, "-m", "pip", "uninstall", "-y", "torch", "torchaudio"],
        [
            sys.executable, "-m", "pip", "install",
            bootstrap.WINDOWS_TORCH_PIN, bootstrap.WINDOWS_TORCHAUDIO_PIN,
            "--index-url", "https://download.pytorch.org/whl/cu128",
        ],
    ]

    # (b) torch not installed -> install CUDA wheels directly
    monkeypatch.setitem(sys.modules, "torch", None)
    installed.clear()
    with patch.object(bootstrap, "run", side_effect=lambda cmd, **kwargs: installed.append(cmd)):
        assert bootstrap._ensure_windows_cuda_torch("https://download.pytorch.org/whl/cu128") is True
    assert installed == [
        [
            sys.executable, "-m", "pip", "install",
            bootstrap.WINDOWS_TORCH_PIN, bootstrap.WINDOWS_TORCHAUDIO_PIN,
            "--index-url", "https://download.pytorch.org/whl/cu128",
        ]
    ]

    # (c) CUDA already active -> do not reinstall
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True)))
    installed.clear()
    with patch.object(bootstrap, "run", side_effect=lambda cmd, **kwargs: installed.append(cmd)):
        assert bootstrap._ensure_windows_cuda_torch("https://download.pytorch.org/whl/cu128") is False
    assert installed == []


def test_find_nvidia_smi_windows_fallback_paths(tmp_path: Path, monkeypatch):
    from bdf_studio.core import platform_utils

    sys32 = tmp_path / "Windows" / "System32"
    sys32.mkdir(parents=True)
    exe = sys32 / "nvidia-smi.exe"
    exe.write_text("", encoding="utf-8")

    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)
    monkeypatch.setattr(platform_utils.shutil, "which", lambda _name: None)
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "Program Files"))

    assert platform_utils.find_nvidia_smi() == str(exe)


def test_start_bat_and_start_ps1_contracts():
    bat_bytes = (ROOT / "start.bat").read_bytes()
    assert b"\r\n" in bat_bytes
    bat = bat_bytes.decode("utf-8")
    for token in (
        "chcp 65001",
        "PYTHONUTF8=1",
        "PYTHONIOENCODING=utf-8",
        "py -3",
        "call npm install",
        "call npm run build",
        "if errorlevel 1",
        "Gyan.FFmpeg",
        "-m bdf_studio.server.app",
        "BDF_STUDIO_HEADLESS_WEB",
        "--open-browser",
    ):
        assert token in bat, f"Missing expected token in start.bat: {token}"
    assert "bdf_studio.desktop" not in bat
    assert "pywebview" not in bat

    ps1 = (ROOT / "start.ps1").read_text(encoding="utf-8")
    for token in (
        "UTF8Encoding",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "$LASTEXITCODE",
        "rubberband",
        "subtitles",
        "Gyan.FFmpeg",
        "bootstrap_models.py",
        "bdf_studio.server.app",
        "function Test-PythonCommand",
        "[switch]$OpenBrowser",
        "[switch]$Web",
        "[switch]$InstallShortcut",
        "install_desktop_shortcut.py",
        "--open-browser",
    ):
        assert token in ps1, f"Missing expected token in start.ps1: {token}"
    assert "bdf_studio.desktop" not in ps1
    assert "pywebview" not in ps1
    assert 'import fastapi, huggingface_hub" *> $null' not in ps1
    assert 'import demucs, faster_whisper, librosa" *> $null' not in ps1
    assert 'import librosa, faster_whisper" *> $null' not in ps1
    assert "`winget" not in ps1
    assert "`subtitles`" not in ps1
    assert ps1.index("bootstrap_models.py") < ps1.index(".[gpu]")

def test_project_load_uses_share_delete_read_on_windows():
    """Project readers must not block atomic replacement on Windows (FILE_SHARE_DELETE)."""
    source = (ROOT / "bdf_studio" / "core" / "models.py").read_text(encoding="utf-8")
    assert "read_text_shared" in source
    utils = (ROOT / "bdf_studio" / "core" / "platform_utils.py").read_text(encoding="utf-8")
    assert "FILE_SHARE_DELETE" in utils or "share_read_write_delete" in utils


def test_concurrent_atomic_save_and_shared_read_roundtrip(tmp_path):
    import threading

    from bdf_studio.core.models import Project, Track

    project = Project(title="shared read")
    project.add_track(Track(name="Lead"))
    path = tmp_path / "shared.openace.json"
    project.save(path)
    failures: list[str] = []
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            try:
                Project.load(path)
            except Exception as exc:  # pragma: no cover - failure path asserted below
                failures.append(str(exc))
                return

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for thread in threads:
        thread.start()
    try:
        for index in range(40):
            project.title = f"shared read {index}"
            project.save(path)
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=5)
    assert failures == []


def test_atomic_replace_windows_rename_fallback_ignores_backup_unlink_error(tmp_path: Path, monkeypatch):
    from bdf_studio.core.platform_utils import atomic_replace

    src = tmp_path / "src.tmp"
    dst = tmp_path / "dst.json"
    dst.write_text("old", encoding="utf-8")
    src.write_text("new", encoding="utf-8")

    def blocked_replace(_a, _b):
        raise PermissionError(5, "WinError 5 Access is denied")

    real_unlink = Path.unlink

    def protected_unlink(self: Path, *args, **kwargs):
        if self.name.endswith(".old"):
            raise PermissionError(32, "AV holds backup file")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr("bdf_studio.core.platform_utils.is_windows", lambda: True)
    monkeypatch.setattr("bdf_studio.core.platform_utils.os.replace", blocked_replace)
    monkeypatch.setattr("bdf_studio.core.platform_utils.time.sleep", lambda _s: None)
    monkeypatch.setattr(Path, "unlink", protected_unlink)

    atomic_replace(src, dst)
    assert dst.read_text(encoding="utf-8") == "new"
    assert not src.exists()


def test_bootstrap_windows_pagefile_warning_uses_page_size(monkeypatch, capsys):
    import ctypes
    import importlib.util

    spec = importlib.util.spec_from_file_location("bootstrap_models_pagefile", ROOT / "scripts" / "bootstrap_models.py")
    assert spec is not None and spec.loader is not None
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)

    monkeypatch.setattr(bootstrap, "is_windows", lambda: True)
    state = {"extra_gib": 24}

    def fake_get_perf(info_ptr, _cb):
        struct = info_ptr._obj
        struct.PageSize = 4096
        struct.PhysicalTotal = 16 * 262144  # 16 GiB in 4 KiB pages
        struct.CommitLimit = struct.PhysicalTotal + state["extra_gib"] * 262144
        return 1

    fake_windll = SimpleNamespace(psapi=SimpleNamespace(GetPerformanceInfo=fake_get_perf))
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    bootstrap._warn_if_windows_commit_limit_low()
    assert "WARNING:" not in capsys.readouterr().out

    state["extra_gib"] = 2
    bootstrap._warn_if_windows_commit_limit_low()
    out = capsys.readouterr().out
    assert "WARNING:" in out
    assert "2.0GB" in out


def test_bootstrap_py313_relaxes_pins_even_on_linux_ampere(tmp_path: Path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("bootstrap_models_py313", ROOT / "scripts" / "bootstrap_models.py")
    assert spec is not None and spec.loader is not None
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)

    req = tmp_path / "requirements.txt"
    req.write_text("torch\nflash-attn>=2.5\nnumpy<2.0\ntransformers==4.41.2\n", encoding="utf-8")

    monkeypatch.setattr(bootstrap, "is_windows", lambda: False)
    monkeypatch.setattr(bootstrap, "sys", SimpleNamespace(version_info=(3, 13, 0)))
    monkeypatch.setattr(bootstrap.tempfile, "gettempdir", lambda: str(tmp_path))
    with patch.object(bootstrap, "_cuda_compute_capability", return_value=(8, 9)):
        filtered = bootstrap._requirements_for_local_hardware(req)

    text = filtered.read_text(encoding="utf-8")
    assert "flash-attn>=2.5" in text
    assert "numpy<2.0" not in text
    assert "transformers==4.41.2" not in text
    assert "numpy>=2.0,<2.6\n" in text
    assert "transformers\n" in text


def test_karaoke_export_bounds_gradient_duration_and_decouples_visualizer_input(tmp_path: Path, monkeypatch):
    import subprocess

    import numpy as np

    from bdf_studio.core.audio import write_wav
    from bdf_studio.core.models import Note, Project, Track
    from bdf_studio.exporters.master import export_lyrics_video

    project = Project(title="Karaoke Regression", bpm=120)
    track = Track(name="Lead")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
    project.add_track(track)
    project.metadata = {
        "karaoke_style": {
            "background_effect": "stage",
            "visualizer": "waveform",
            "visualizer_position": "bottom",
        }
    }

    wav = tmp_path / "master.wav"
    write_wav(wav, np.zeros(14400, dtype=np.float32), 24000, normalize=False)

    captured: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        captured.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    export_lyrics_video(project, wav, tmp_path / "out.mp4")

    assert len(captured) == 1
    cmd = captured[0]
    assert "-nostdin" in cmd
    preset_idx = cmd.index("-preset")
    assert cmd[preset_idx + 1] == "veryfast"

    lavfi_idx = cmd.index("-f")
    assert cmd[lavfi_idx + 1] == "lavfi"
    assert cmd[lavfi_idx - 2 : lavfi_idx] == ["-t", "0.600"]
    gradient_arg = cmd[lavfi_idx + 3]
    assert cmd[lavfi_idx + 2] == "-i"
    assert "s=640x360" in gradient_arg
    assert ":d=0.600" in gradient_arg

    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "[0:v]scale=1920:1080:flags=bilinear,format=rgba[bg]" in fc
    assert "[4:a]showwaves=" in fc
    assert "[1:a]showwaves" not in fc
    assert ",fps=30" not in fc
    assert "[scenebg][visualizer]overlay=0:" in fc
    assert ":format=auto:eof_action=pass[scene]" in fc


def test_strip_and_sanitize_windows_verbatim_paths(tmp_path: Path, monkeypatch):
    from bdf_studio.core import platform_utils

    cjk_verbatim = r"\\?\C:\Users\李家华\AppData\Local\BDF Studio\resources\runtime\python\Lib\site-packages"
    assert (
        platform_utils.strip_windows_verbatim_prefix(cjk_verbatim)
        == r"C:\Users\李家华\AppData\Local\BDF Studio\resources\runtime\python\Lib\site-packages"
    )
    assert platform_utils.strip_windows_verbatim_prefix(r"\\?\UNC\server\share\dir") == r"\\server\share\dir"
    long_verbatim = "\\\\?\\C:\\" + ("a" * 250) + "\\site-packages"
    assert platform_utils.strip_windows_verbatim_prefix(long_verbatim) == long_verbatim

    g2pm_dir = tmp_path / "测试用户" / "g2pM"
    g2pm_dir.mkdir(parents=True)
    cedict = g2pm_dir / "digest_cedict.pkl"
    cedict.write_bytes(b"g2pm-test-cedict")

    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)
    fake_site_entry = "\\\\?\\" + str(g2pm_dir.parent)
    fake_sys_path = [fake_site_entry, *sys.path]
    monkeypatch.setattr(platform_utils.sys, "path", fake_sys_path)
    monkeypatch.setenv("PYTHONPATH", fake_site_entry)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", "\\\\?\\" + str(tmp_path / "data"))

    cleaned = platform_utils.sanitize_windows_verbatim_runtime_paths()
    assert cleaned[0] == str(g2pm_dir.parent)
    assert fake_sys_path[0] == str(g2pm_dir.parent)
    assert not os.environ["PYTHONPATH"].startswith("\\\\?\\")
    assert not os.environ["BDF_STUDIO_DATA_DIR"].startswith("\\\\?\\")

    if os.name == "nt":
        import errno

        broken_concat = "\\\\?\\" + str(g2pm_dir) + "/digest_cedict.pkl"
        try:
            with open(broken_concat, "rb"):
                raise AssertionError("Expected Win32 CreateFileW to reject mixed \\\\?\\ and /")
        except OSError as exc:
            assert exc.errno == errno.EINVAL

        sanitized_dir = platform_utils.strip_windows_verbatim_prefix("\\\\?\\" + str(g2pm_dir))
        with open(sanitized_dir + "/digest_cedict.pkl", "rb") as handle:
            assert handle.read() == b"g2pm-test-cedict"

