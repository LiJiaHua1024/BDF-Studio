import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from bdf_studio.core.models import Note, Project, RenderJobStatus, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.render_fingerprint import vocal_render_input_hash
from bdf_studio.server.bootstrap_manager import BootstrapInstallManager
from bdf_studio.server.events import EventBus
from bdf_studio.server.render_service import RenderService
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent


def _load_bootstrap_module():
    spec = importlib.util.spec_from_file_location(
        "bootstrap_models",
        ROOT / "scripts" / "bootstrap_models.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base: str) -> None:
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def test_bootstrap_models_vocal_only_skips_acestep_and_emits_steps(tmp_path: Path, capsys):
    bootstrap = _load_bootstrap_module()
    soulx_dir = tmp_path / "external" / "SoulX-Singer"
    soulx_dir.mkdir(parents=True)
    downloads: list[str] = []
    patches: list[str] = []

    with (
        patch.object(bootstrap, "ensure_soulx_source", return_value=soulx_dir) as clone_soulx,
        patch.object(bootstrap, "ensure_acestep_source") as clone_acestep,
        patch.object(bootstrap, "apply_git_patch", side_effect=lambda _repo, patch_path: patches.append(patch_path.name)),
        patch.object(bootstrap, "download_hf", side_effect=lambda repo_id, _dir, endpoint=None: downloads.append(repo_id)),
        patch.object(bootstrap.shutil, "which", return_value="/usr/bin/ffmpeg"),
        patch.object(sys, "argv", ["bootstrap_models.py", "--vocal-only"]),
    ):
        assert bootstrap.main() == 0

    clone_soulx.assert_called_once()
    clone_acestep.assert_not_called()
    assert patches == [
        "soulx_transformers_position_embeddings.patch",
        "soulx_sdpa_and_infer_speedup.patch",
        "soulx_english_asr_fallback.patch",
    ]
    assert downloads == [
        "Soul-AILab/SoulX-Singer",
        "Soul-AILab/SoulX-Singer-Preprocess",
    ]
    out = capsys.readouterr().out
    assert "[BDF_STUDIO_STEP 1/3]" in out
    assert "[BDF_STUDIO_STEP 3/3]" in out


def test_bootstrap_install_manager_progress_conflict_failure_and_cancel(tmp_path: Path):
    bus = EventBus()

    def build_success_cmd(*, profile, use_china_mirror, install_deps, hf_endpoint, pypi_mirror):
        script = (
            "import sys, time\n"
            "print('[BDF_STUDIO_STEP 1/2] Step one', flush=True)\n"
            "time.sleep(0.05)\n"
            "print('[BDF_STUDIO_STEP 2/2] Step two', flush=True)\n"
            "print('done', flush=True)\n"
        )
        return [sys.executable, "-u", "-c", script]

    manager = BootstrapInstallManager(tmp_path, bus, command_builder=build_success_cmd)
    assert manager.status_dict()["status"] == "idle"
    started = manager.start(profile="vocal", use_china_mirror=True, install_deps=False)
    assert started["status"] == "running"

    deadline = time.time() + 5
    while time.time() < deadline:
        state = manager.status_dict()
        if state["status"] == "completed":
            break
        time.sleep(0.03)
    state = manager.status_dict()
    assert state["status"] == "completed"
    assert state["progress"] == 1.0
    assert any("Step two" in line for line in state["logs"])

    def build_slow_cmd(**_kwargs):
        return [sys.executable, "-u", "-c", "import time; print('[BDF_STUDIO_STEP 1/3] Working', flush=True); time.sleep(10)"]

    slow_manager = BootstrapInstallManager(tmp_path, bus, command_builder=build_slow_cmd)
    slow_manager.start(profile="vocal", install_deps=False)
    with pytest.raises(RuntimeError, match="already running"):
        slow_manager.start(profile="vocal", install_deps=False)
    cancelled = slow_manager.cancel()
    assert cancelled["status"] == "cancelled"

    def build_fail_cmd(**_kwargs):
        return [sys.executable, "-u", "-c", "import sys; print('fatal download failure', flush=True); sys.exit(2)"]

    fail_manager = BootstrapInstallManager(tmp_path, bus, command_builder=build_fail_cmd)
    fail_manager.start(profile="full", install_deps=False)
    deadline = time.time() + 5
    while time.time() < deadline:
        failed = fail_manager.status_dict()
        if failed["status"] != "running":
            break
        time.sleep(0.03)
    assert failed["status"] == "failed"
    assert failed["exit_code"] == 2
    assert "fatal download failure" in (failed["error"] or "")


def test_system_install_http_routes_roundtrip(tmp_path: Path, monkeypatch):
    from bdf_studio.server import app as server_app

    script = (
        "import sys\n"
        "print('[BDF_STUDIO_STEP 1/1] Installed ok', flush=True)\n"
    )
    local_manager = BootstrapInstallManager(
        tmp_path,
        server_app.event_bus,
        command_builder=lambda **_kwargs: [sys.executable, "-u", "-c", script],
    )
    monkeypatch.setattr(server_app, "bootstrap_manager", local_manager)

    with TestClient(server_app.app) as client:
        idle = client.get("/api/system/install/status")
        assert idle.status_code == 200
        assert idle.json()["status"] == "idle"

        bad = client.post("/api/system/install/start", json={"profile": "invalid"})
        assert bad.status_code == 422

        ok = client.post("/api/system/install/start", json={"profile": "vocal", "use_china_mirror": True})
        assert ok.status_code == 200

        deadline = time.time() + 5
        final = ok.json()
        while time.time() < deadline and final["status"] == "running":
            final = client.get("/api/system/install/status").json()
            time.sleep(0.03)
        assert final["status"] == "completed"
        assert final["progress"] == 1.0


@pytest.mark.asyncio
async def test_render_vocal_auto_resolves_bundled_demo_voice_without_breaking_fingerprint(tmp_path: Path):
    store = ProjectStore(tmp_path / "projects")
    project = Project(title="Auto Demo Voice")
    track = Track(name="Lead Vocal", type=TrackType.VOCAL, language="zh")
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    project.add_track(track)
    store.save(project)

    class RecordingEngine:
        def __init__(self):
            self.seen_paths: list[str | None] = []
            self.seen_voice_ids: list[str | None] = []

        def render_score(self, _project, synth_track, output_path: Path, **_kwargs):
            self.seen_paths.append(synth_track.reference_voice_path)
            self.seen_voice_ids.append(synth_track.voice_id)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            import numpy as np
            import soundfile as sf

            sr = 24000
            t = np.arange(sr // 2) / sr
            sf.write(str(output_path), 0.1 * np.sin(2 * np.pi * 261.63 * t), sr, subtype="PCM_16")
            return output_path

    service = RenderService(store, tmp_path / "renders")
    service.fixture_mode = False
    engine = RecordingEngine()
    service.vocal_engine = engine
    service.vocal_engine_name = "TestEngine"

    job = service.create_job(project.id, "svs_score", track.id)
    done = await service.run_vocal_render(job.id)
    assert done.status == RenderJobStatus.COMPLETED, done.error
    assert engine.seen_voice_ids == ["premade-studio-female-en"]
    assert engine.seen_paths and Path(engine.seen_paths[0]).exists()

    reloaded = store.get(project.id)
    reloaded_track = reloaded.track(track.id)
    assert reloaded_track.voice_id == "zero-shot-reference"
    assert reloaded_track.reference_voice_path is None
    assert reloaded_track.render_fingerprint == vocal_render_input_hash(reloaded, reloaded_track)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_onboarding_guide_preview_and_click_outside_e2e(tmp_path: Path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = str(port)
    env.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
            )
            page = browser.new_page(viewport={"width": 1360, "height": 860})
            errors: list[str] = []
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: errors.append(str(err)))

            page.goto(base, wait_until="networkidle")
            welcome_close = page.locator(".first-run-welcome-close")
            if welcome_close.count():
                welcome_close.click()
                page.wait_for_selector(".first-run-welcome", state="detached", timeout=4000)
            page.wait_for_selector(".v2-empty-roll-hint", timeout=10000)

            # Empty voice setup nudge appears when SoulX-Singer is not installed in fresh temp data/repo.
            diag = httpx.get(f"{base}/api/system/diagnostics").json()
            soulx_ready = any(m["id"] == "soulx_singer" and m["status"] == "ready" for m in diag["models"])
            if not soulx_ready:
                page.wait_for_selector(".bdf-setup-nudge", timeout=5000)

            # Click-outside closes Voice Library popover cleanly.
            page.locator(".voice-library-toggle").first.click()
            page.wait_for_selector(".voice-library-popover", timeout=4000)
            page.locator(".arrangement-view canvas").click(position={"x": 620, "y": 40})
            page.wait_for_timeout(150)
            assert page.locator(".voice-library-popover").count() == 0

            # Draw one note on Lead Vocal via double-click on the PianoRoll canvas.
            roll = page.locator(".piano-roll-canvas")
            box = roll.bounding_box()
            assert box is not None
            roll.dblclick(position={"x": min(box["width"] - 40, 140), "y": box["height"] * 0.45})
            page.wait_for_timeout(300)
            assert page.locator(".v2-empty-roll-hint").count() == 0

            # Press Play and confirm unrendered vocal guide preview triggers instead of silent noop.
            page.locator("button.play-button").first.click()
            page.wait_for_timeout(350)
            preview_count = page.evaluate("window.__bdfStudioVocalGuidePreviewCount || 0")
            assert preview_count > 0, f"expected live vocal guide preview oscillators, got {preview_count}"

            # Stop playback cleanly.
            page.keyboard.press("Space")
            page.wait_for_timeout(120)

            # Trying to render vocal without SoulX-Singer guides cleanly to Setup + visible alert instead of silent failure.
            if not soulx_ready:
                page.locator(".studio-drawer-toggle").click()
                page.wait_for_selector(".render-button", timeout=5000)
                page.locator(".render-button").click()
                page.wait_for_selector(".bdf-render-alert", timeout=4000)
                assert page.locator("#inspector-system").count() == 1

            assert not errors, json.dumps(errors)
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


def test_bootstrap_install_manager_inherits_parent_env_and_enforces_utf8(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_TEST_INHERITED", "inherited-ok")
    bus = EventBus()
    script = (
        "import os\n"
        "print('|'.join([\n"
        "  os.environ.get('BDF_STUDIO_TEST_INHERITED', ''),\n"
        "  '1' if os.environ.get('PATH') else '0',\n"
        "  os.environ.get('PYTHONUNBUFFERED', ''),\n"
        "  os.environ.get('PYTHONUTF8', ''),\n"
        "  os.environ.get('PYTHONIOENCODING', ''),\n"
        "]), flush=True)\n"
    )
    manager = BootstrapInstallManager(
        tmp_path,
        bus,
        command_builder=lambda **_kwargs: [sys.executable, "-u", "-c", script],
    )
    manager.start(profile="vocal", install_deps=False)

    deadline = time.time() + 5
    while time.time() < deadline:
        state = manager.status_dict()
        if state["status"] != "running":
            break
        time.sleep(0.03)
    state = manager.status_dict()
    assert state["status"] == "completed", state
    assert "inherited-ok|1|1|1|utf-8" in state["logs"]


def test_find_git_prefers_path_and_checks_windows_candidates(tmp_path: Path, monkeypatch):
    from bdf_studio.core import platform_utils

    with patch.object(platform_utils.shutil, "which", return_value="/usr/bin/git"):
        assert platform_utils.find_git() == "git"

    pf = tmp_path / "ProgramFiles"
    git_exe = pf / "Git" / "cmd" / "git.exe"
    git_exe.parent.mkdir(parents=True)
    git_exe.write_text("", encoding="utf-8")

    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "Missing86"))
    monkeypatch.delenv("LocalAppData", raising=False)
    monkeypatch.delenv("USERPROFILE", raising=False)
    with (
        patch.object(platform_utils.shutil, "which", return_value=None),
        patch.object(platform_utils, "is_windows", return_value=True),
    ):
        assert platform_utils.find_git() == str(git_exe)

    git_exe.unlink()
    with (
        patch.object(platform_utils.shutil, "which", return_value=None),
        patch.object(platform_utils, "is_windows", return_value=True),
    ):
        assert platform_utils.find_git() is None


def test_clone_or_update_uses_github_zip_when_git_missing_and_rejects_zip_slip(tmp_path: Path):
    import io
    import zipfile

    from bdf_studio.engines import downloader

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("SoulX-Singer-main/soulxsinger/__init__.py", "VERSION = '1.0'\n")
        zf.writestr("SoulX-Singer-main/requirements.txt", "numpy\n")
    archive_bytes = buf.getvalue()

    class _FakeResponse:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield archive_bytes[:32]
            yield archive_bytes[32:]

    class _FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, _method: str, _url: str):
            return _FakeResponse()

    dest = tmp_path / "external" / "SoulX-Singer"
    with (
        patch.object(downloader, "find_git", return_value=None),
        patch.object(downloader.httpx, "Client", _FakeClient),
    ):
        assert downloader.clone_or_update(downloader.SOULX_REPO, dest) == dest

    assert (dest / "soulxsinger" / "__init__.py").read_text(encoding="utf-8") == "VERSION = '1.0'\n"
    assert (dest / "requirements.txt").read_text(encoding="utf-8") == "numpy\n"

    bad_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "pwned")
    with pytest.raises(ValueError, match="Unsafe parent traversal"):
        downloader._safe_extract_zip(bad_zip, tmp_path / "extracted")
    assert not (tmp_path / "escape.txt").exists()


def test_apply_git_patch_python_fallback_handles_multi_hunk_crlf_and_idempotency(tmp_path: Path, capsys):
    bootstrap = _load_bootstrap_module()
    (tmp_path / ".git").mkdir()
    repo = tmp_path / "external" / "repo"
    mod = repo / "pkg" / "module.py"
    mod.parent.mkdir(parents=True)
    mod.write_bytes(b"line1\r\nold_a\r\nline3\r\nline4\r\nold_b\r\nline6\r\n")

    patch_file = tmp_path / "compat.patch"
    patch_file.write_text(
        "--- a/pkg/module.py\n"
        "+++ b/pkg/module.py\n"
        "@@ -1,3 +1,4 @@\n"
        " line1\n"
        "-old_a\n"
        "+new_a1\n"
        "+new_a2\n"
        " line3\n"
        "@@ -4,3 +5,3 @@\n"
        " line4\n"
        "-old_b\n"
        "+new_b\n"
        " line6\n",
        encoding="utf-8",
    )

    with patch.object(bootstrap, "find_git", return_value=None):
        bootstrap.apply_git_patch(repo, patch_file)
    out1 = capsys.readouterr().out
    assert "Applied compatibility patch (pure Python)" in out1
    raw_after = mod.read_bytes()
    assert b"\r\n" in raw_after
    assert raw_after == b"line1\r\nnew_a1\r\nnew_a2\r\nline3\r\nline4\r\nnew_b\r\nline6\r\n"

    # Even with git available and an enclosing parent .git, ZIP-extracted subrepo stays idempotent via pure-Python fallback.
    with patch.object(bootstrap, "find_git", return_value="git"):
        bootstrap.apply_git_patch(repo, patch_file)
    out2 = capsys.readouterr().out
    assert "Compatibility patch already applied" in out2
    assert mod.read_bytes() == raw_after


def test_windows_msvc_env_returns_none_when_comspec_missing(tmp_path: Path, monkeypatch):
    bootstrap = _load_bootstrap_module()
    vcvars = (
        tmp_path
        / "pf86"
        / "Microsoft Visual Studio"
        / "2022"
        / "BuildTools"
        / "VC"
        / "Auxiliary"
        / "Build"
        / "vcvarsall.bat"
    )
    vcvars.parent.mkdir(parents=True)
    vcvars.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))

    with (
        patch.object(bootstrap, "is_windows", return_value=True),
        patch.object(bootstrap.subprocess, "run", side_effect=FileNotFoundError("cmd missing")),
    ):
        assert bootstrap._windows_msvc_env() is None


def test_windows_requirements_preserve_numpy2_and_relax_active_dll_pins(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    bootstrap = _load_bootstrap_module()
    req = tmp_path / "requirements.txt"
    req.write_text(
        "numpy<2.0.0\n"
        "scipy==1.15.3\n"
        "numba==0.63.1\n"
        "soundfile==0.13.1\n"
        "matplotlib==3.10.8\n"
        "librosa==0.11.0\n"
        "numpy>=1.24\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(bootstrap, "is_windows", lambda: True)
    monkeypatch.setattr(bootstrap, "sys", SimpleNamespace(version_info=(3, 12, 8)))
    monkeypatch.setattr(bootstrap.tempfile, "gettempdir", lambda: str(tmp_path))
    with patch.object(bootstrap, "_cuda_compute_capability", return_value=(8, 6)):
        filtered = bootstrap._requirements_for_local_hardware(req)

    text = filtered.read_text(encoding="utf-8")
    assert "numpy<2.0.0" not in text
    assert "numpy>=2.0,<2.6\n" in text
    assert "scipy>=1.15.3\n" in text
    assert "numba>=0.63.1\n" in text
    assert "soundfile>=0.13.1\n" in text
    assert "matplotlib>=3.10.8\n" in text
    assert "librosa==0.11.0\n" in text
    assert "numpy>=1.24\n" in text


def test_non_windows_py312_preserves_installed_numpy2_abi(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    bootstrap = _load_bootstrap_module()
    req = tmp_path / "requirements.txt"
    req.write_text("numpy<2.0.0\nscipy==1.15.3\n", encoding="utf-8")

    monkeypatch.setattr(bootstrap, "is_windows", lambda: False)
    monkeypatch.setattr(bootstrap, "sys", SimpleNamespace(version_info=(3, 12, 8)))
    monkeypatch.setattr(bootstrap, "_installed_numpy_major", lambda: 2)
    monkeypatch.setattr(bootstrap.tempfile, "gettempdir", lambda: str(tmp_path))
    with patch.object(bootstrap, "_cuda_compute_capability", return_value=(8, 6)):
        filtered = bootstrap._requirements_for_local_hardware(req)

    text = filtered.read_text(encoding="utf-8")
    assert "numpy>=2.0,<2.6\n" in text
    assert "scipy==1.15.3\n" in text


def test_scientific_abi_repair_recovers_or_raises_actionable_hint():
    bootstrap = _load_bootstrap_module()
    mismatch = "ValueError: numpy.dtype size changed, may indicate binary incompatibility. Expected 96 from C header, got 88 from PyObject"

    with (
        patch.object(bootstrap, "_verify_scientific_abi_subprocess", side_effect=[(False, mismatch), (True, "2.3.5 1.18.1")]),
        patch.object(bootstrap, "pip_install_packages") as repair_install,
    ):
        bootstrap._ensure_scientific_abi_or_repair("https://mirror.invalid/simple")
    repair_install.assert_called_once_with(
        ["--upgrade", "numpy>=2.0,<2.6", "scipy>=1.15.3", "numba>=0.63.1"],
        "https://mirror.invalid/simple",
    )

    with (
        patch.object(bootstrap, "_verify_scientific_abi_subprocess", return_value=(False, mismatch)),
        patch.object(bootstrap, "pip_install_packages"),
        pytest.raises(RuntimeError, match="Close BDF Studio completely and re-run start.bat"),
    ):
        bootstrap._ensure_scientific_abi_or_repair("")


def test_nltk_g2p_data_subprocess_uses_child_python():
    bootstrap = _load_bootstrap_module()
    with patch.object(bootstrap, "run") as run_mock:
        bootstrap._ensure_nltk_g2p_data_subprocess()

    cmd = run_mock.call_args.args[0]
    assert cmd[0] == sys.executable
    assert cmd[1] == "-c"
    assert "averaged_perceptron_tagger_eng" in cmd[2]


def _build_synthetic_soulx_preimage(bootstrap, p1: Path, p2: Path) -> tuple[str, str]:
    """Build exact pre-patch llama.py and flow_matching.py stubs matching real SoulX patch hunks."""
    p1_files = {fp.rel_path: fp for fp in bootstrap._parse_unified_diff(p1.read_text(encoding="utf-8"))}
    p2_files = {fp.rel_path: fp for fp in bootstrap._parse_unified_diff(p2.read_text(encoding="utf-8"))}

    # Build post-p1 llama.py so p2 aligns at its exact hunks, then reverse-apply p1 for upstream preimage.
    llama_p1 = p1_files["soulxsinger/models/modules/llama.py"]
    llama_p2 = p2_files["soulxsinger/models/modules/llama.py"]
    llama_max = max(
        *(h.new_start + len(h.new_lines) for h in llama_p1.hunks),
        *(h.old_start + len(h.old_lines) for h in llama_p2.hunks),
    ) + 5
    post_p1_lines = [f"# llama filler line {i + 1}" for i in range(llama_max)]
    for h in llama_p1.hunks:
        start = h.new_start - 1
        post_p1_lines[start : start + len(h.new_lines)] = h.new_lines
    for h in llama_p2.hunks:
        start = h.old_start - 1
        post_p1_lines[start : start + len(h.old_lines)] = h.old_lines
    pre_llama_lines = bootstrap._apply_hunks_to_lines(post_p1_lines, llama_p1.hunks, reverse=True)
    assert pre_llama_lines is not None

    flow_p2 = p2_files["soulxsinger/models/modules/flow_matching.py"]
    flow_max = max(h.old_start + len(h.old_lines) for h in flow_p2.hunks) + 5
    pre_flow_lines = [f"# flow filler line {i + 1}" for i in range(flow_max)]
    for h in flow_p2.hunks:
        start = h.old_start - 1
        pre_flow_lines[start : start + len(h.old_lines)] = h.old_lines

    return "\n".join(pre_llama_lines) + "\n", "\n".join(pre_flow_lines) + "\n"


def test_real_soulx_patch_stack_handles_fresh_repeat_upgrade_and_corrupt_states(tmp_path: Path):
    bootstrap = _load_bootstrap_module()
    p1 = ROOT / "scripts" / "patches" / "soulx_transformers_position_embeddings.patch"
    p2 = ROOT / "scripts" / "patches" / "soulx_sdpa_and_infer_speedup.patch"
    pre_llama, pre_flow = _build_synthetic_soulx_preimage(bootstrap, p1, p2)

    repo = tmp_path / "SoulX-Singer"
    mod_dir = repo / "soulxsinger" / "models" / "modules"
    mod_dir.mkdir(parents=True)
    llama = mod_dir / "llama.py"
    flow = mod_dir / "flow_matching.py"
    llama.write_text(pre_llama, encoding="utf-8")
    flow.write_text(pre_flow, encoding="utf-8")

    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "upstream"], cwd=repo, check=True)

    # (a) Fresh install applies p1 -> p2 cleanly
    bootstrap.apply_git_patch_stack(repo, [p1, p2])
    fully_patched_llama = llama.read_text(encoding="utf-8")
    fully_patched_flow = flow.read_text(encoding="utf-8")
    assert 'layer_config._attn_implementation = "sdpa"' in fully_patched_llama
    assert "precomputed_cond_emb" in fully_patched_flow

    # (b) Immediate 2nd repeat install is idempotent (regression for 'llama.py: patch does not apply')
    bootstrap.apply_git_patch_stack(repo, [p1, p2])
    assert llama.read_text(encoding="utf-8") == fully_patched_llama
    assert flow.read_text(encoding="utf-8") == fully_patched_flow

    # (c) Upgrading an older checkout with only Patch 1 applied cleanly applies Patch 2
    subprocess.run(["git", "checkout", "--", "."], cwd=repo, check=True)
    bootstrap.apply_git_patch(repo, p1)
    assert 'layer_config._attn_implementation = "eager"' in llama.read_text(encoding="utf-8")
    bootstrap.apply_git_patch_stack(repo, [p1, p2])
    assert llama.read_text(encoding="utf-8") == fully_patched_llama
    assert flow.read_text(encoding="utf-8") == fully_patched_flow

    # (d) Partial/corrupted edit in llama.py self-heals via clean checkout and re-applies [p1, p2]
    llama.write_text(
        llama.read_text(encoding="utf-8").replace('layer_config._attn_implementation = "sdpa"', "# corrupted"),
        encoding="utf-8",
    )
    bootstrap.apply_git_patch_stack(repo, [p1, p2])
    assert llama.read_text(encoding="utf-8") == fully_patched_llama
    assert flow.read_text(encoding="utf-8") == fully_patched_flow
