"""Stage an isolated standalone Windows Python + CPU dependencies + FFmpeg runtime for Tauri v2."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = REPO_ROOT / "src-tauri" / "resources" / "runtime"
FALLBACK_ASSET_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261211/"
    "cpython-3.12.16%2B20261211-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
)


def _github_headers() -> dict[str, str]:
    headers = {"User-Agent": "BDFStudio-Build/1.0"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def resolve_python_standalone_url() -> str:
    """Resolve the latest Python 3.12 x86_64 Windows standalone archive URL with pinned fallback."""
    api_url = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest"
    try:
        req = urllib.request.Request(api_url, headers=_github_headers())
        with urllib.request.urlopen(req, timeout=20) as resp:
            release = json.loads(resp.read().decode("utf-8"))
        for asset in release.get("assets") or []:
            name = str(asset.get("name") or "")
            if (
                name.startswith("cpython-3.12.")
                and "x86_64-pc-windows-msvc-install_only_stripped.tar.gz" in name
            ):
                return str(asset["browser_download_url"])
    except Exception as exc:
        print(f"[stage] GitHub API lookup fell back cleanly ({exc}); using pinned 20261211 URL.")
    return FALLBACK_ASSET_URL


def download_file(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "BDFStudio-Build/1.0"})
    with urllib.request.urlopen(req, timeout=180) as resp, dst.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 256)


def find_real_ffmpeg_bin_dir() -> Path | None:
    """Find the real ffmpeg.exe bin directory (skipping small Chocolatey shim wrappers)."""
    candidates: list[Path] = []
    choco_root = Path(os.environ.get("ChocolateyInstall", r"C:\ProgramData\chocolatey"))
    lib_dir = choco_root / "lib"
    if lib_dir.is_dir():
        for exe in lib_dir.rglob("ffmpeg.exe"):
            candidates.append(exe)
    env_bin = shutil.which("ffmpeg")
    if env_bin:
        candidates.append(Path(env_bin))
    for candidate in candidates:
        try:
            if candidate.is_file() and candidate.stat().st_size > 2 * 1024 * 1024:
                return candidate.parent
        except OSError:
            continue
    return None


def prune_python_tree(python_dir: Path) -> None:
    """Trim non-essential caches and stdlib/site-packages test suites to slim the NSIS installer."""
    for cache_dir in list(python_dir.rglob("__pycache__")):
        shutil.rmtree(cache_dir, ignore_errors=True)
    for pyc in list(python_dir.rglob("*.py[co]")):
        pyc.unlink(missing_ok=True)
    site_packages = python_dir / "Lib" / "site-packages"
    if site_packages.is_dir():
        for test_dir_name in ("tests", "test"):
            for d in list(site_packages.glob(f"*/{test_dir_name}")):
                if d.is_dir():
                    shutil.rmtree(d, ignore_errors=True)


def stage_runtime() -> None:
    if not (REPO_ROOT / "frontend" / "dist" / "index.html").is_file():
        raise RuntimeError("frontend/dist/index.html is missing; run `npm run build` in frontend/ first.")

    if RUNTIME_DIR.exists():
        shutil.rmtree(RUNTIME_DIR)
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    (RUNTIME_DIR / ".gitkeep").write_text("", encoding="utf-8")

    # 1. Extract standalone Python 3.12 Windows x64 runtime
    url = resolve_python_standalone_url()
    print(f"[stage] Downloading standalone Python: {url}")
    with tempfile.TemporaryDirectory(prefix="bdf-stage-") as tmpdir:
        archive_path = Path(tmpdir) / "python-standalone.tar.gz"
        download_file(url, archive_path)
        with tarfile.open(archive_path, "r:gz") as tf:
            tf.extractall(RUNTIME_DIR, filter="data")

    py_dir = RUNTIME_DIR / "python"
    py_exe = py_dir / "python.exe"
    if not py_exe.is_file():
        raise RuntimeError(f"Expected python.exe inside {py_dir} after extraction")

    # 2. Install BDF Studio pure-CPU backend dependencies into the standalone Python
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    subprocess.run(
        [str(py_exe), "-m", "pip", "install", "--no-cache-dir", "--upgrade", "pip"],
        check=True,
        env=env,
    )
    subprocess.run(
        [str(py_exe), "-m", "pip", "install", "--no-cache-dir", "--no-warn-script-location", str(REPO_ROOT)],
        check=True,
        env=env,
    )

    # 3. Copy application modules & prebuilt frontend UI dist
    app_dir = RUNTIME_DIR / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        REPO_ROOT / "bdf_studio",
        app_dir / "bdf_studio",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    if (REPO_ROOT / "scripts").is_dir():
        shutil.copytree(
            REPO_ROOT / "scripts",
            app_dir / "scripts",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )
    (app_dir / "frontend").mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_ROOT / "frontend" / "dist", app_dir / "frontend" / "dist")
    for doc_name in ("pyproject.toml", "LICENSE", "README.md"):
        src = REPO_ROOT / doc_name
        if src.is_file():
            shutil.copyfile(src, app_dir / doc_name)

    # 4. Copy real portable FFmpeg/FFprobe binaries + DLLs
    ff_src = find_real_ffmpeg_bin_dir()
    if ff_src is None:
        raise RuntimeError("Could not locate a full real ffmpeg.exe installation (>2 MB) to bundle.")
    ff_dst = RUNTIME_DIR / "ffmpeg" / "bin"
    ff_dst.mkdir(parents=True, exist_ok=True)
    for item in ff_src.iterdir():
        if item.is_file() and item.suffix.lower() in {".exe", ".dll"}:
            shutil.copyfile(item, ff_dst / item.name)
    staged_ff = ff_dst / "ffmpeg.exe"
    if not staged_ff.is_file():
        raise RuntimeError(f"Staged ffmpeg.exe missing from {ff_dst}")

    ff_filters = subprocess.run(
        [str(staged_ff), "-hide_banner", "-filters"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    if "rubberband" not in ff_filters.stdout or "subtitles" not in ff_filters.stdout:
        raise RuntimeError("Staged portable FFmpeg lacks required rubberband or subtitles filter.")

    # 5. Prune caches and smoke-import the entire server stack inside standalone Python
    prune_python_tree(py_dir)
    verify_env = dict(env)
    verify_env["BDF_STUDIO_FRONTEND_DIST"] = str(app_dir / "frontend" / "dist")
    verify_env["BDF_STUDIO_DESKTOP_SHELL"] = "tauri"
    subprocess.run(
        [
            str(py_exe),
            "-c",
            "import fastapi, uvicorn, numpy, scipy, soundfile, onnxruntime, bdf_studio.server.app; print('STAGED_RUNTIME_OK')",
        ],
        cwd=str(app_dir),
        env=verify_env,
        check=True,
    )
    print(f"[stage] Windows Tauri runtime staged cleanly at {RUNTIME_DIR}")


if __name__ == "__main__":
    stage_runtime()
