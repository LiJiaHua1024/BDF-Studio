from __future__ import annotations

import inspect
import os
import re
import shutil
import stat
import sys
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

import httpx

from bdf_studio.core.platform_utils import (
    find_git,
    is_windows,
    subprocess_no_window_kwargs,
    utf8_subprocess_env,
)

from .base import EngineUnavailable

SOULX_REPO = "https://github.com/Soul-AILab/SoulX-Singer.git"
ACESTEP_REPO = "https://github.com/ace-step/ACE-Step-1.5.git"
_GITHUB_REPO_RE = re.compile(r"^https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$")


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def external_dir() -> Path:
    return repo_root() / "external"


def _github_zip_urls(url: str) -> list[str]:
    match = _GITHUB_REPO_RE.match(url.strip())
    if not match:
        return []
    owner, repo = match.group(1), match.group(2)
    return [
        f"https://codeload.github.com/{owner}/{repo}/zip/HEAD",
        f"https://github.com/{owner}/{repo}/archive/refs/heads/main.zip",
        f"https://github.com/{owner}/{repo}/archive/refs/heads/master.zip",
    ]


def _log_stderr(message: str) -> None:
    sys.stderr.write(f"{message}\n")
    sys.stderr.flush()


_MAX_SOURCE_ZIP_MEMBERS = 25000
_MAX_SOURCE_ZIP_BYTES = 2 * 1024 * 1024 * 1024


def _safe_extract_zip(archive_path: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=f".{destination.name}-extract-", dir=destination.parent))
    stage_root = stage_dir.resolve()
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_SOURCE_ZIP_MEMBERS:
                raise ValueError(f"ZIP archive exceeds member limit ({_MAX_SOURCE_ZIP_MEMBERS})")
            total_written = 0
            for info in infos:
                normalized = info.filename.replace("\\", "/")
                if not normalized:
                    continue
                mode = (info.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    raise ValueError(f"Unsafe symlink entry in ZIP archive: {info.filename!r}")
                if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
                    raise ValueError(f"Unsafe absolute path in ZIP archive: {info.filename!r}")
                posix = PurePosixPath(normalized)
                if ".." in posix.parts:
                    raise ValueError(f"Unsafe parent traversal in ZIP archive: {info.filename!r}")
                target = (stage_dir / posix.as_posix()).resolve()
                if target != stage_root and not target.is_relative_to(stage_root):
                    raise ValueError(f"ZIP entry escapes staging directory: {info.filename!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > _MAX_SOURCE_ZIP_BYTES:
                            raise ValueError("ZIP archive exceeds uncompressed size limit")
                        dst.write(chunk)

        entries = list(stage_dir.iterdir())
        if len(entries) == 1 and entries[0].is_dir():
            source_root = entries[0]
        else:
            source_root = stage_dir

        if destination.exists():
            shutil.rmtree(destination)
        shutil.move(str(source_root), str(destination))
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def _git_install_hint() -> str:
    if is_windows():
        return "Install Git for Windows (`winget install Git.Git`) or retry after network recovery."
    return "Install `git` and retry."


def _download_github_zip(url: str, destination: Path) -> Path:
    candidates = _github_zip_urls(url)
    if not candidates:
        raise RuntimeError(f"Cannot fetch {url} without git installed. {_git_install_hint()}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{destination.name}-", suffix=".zip", dir=destination.parent)
    os.close(fd)
    archive_path = Path(tmp_name)
    last_error: str = "no archive candidates succeeded"

    try:
        timeout = httpx.Timeout(30.0, read=120.0)
        with httpx.Client(follow_redirects=True, timeout=timeout) as client:
            for candidate_url in candidates:
                try:
                    with client.stream("GET", candidate_url) as response:
                        if response.status_code != 200:
                            last_error = f"HTTP {response.status_code} from {candidate_url}"
                            continue
                        with archive_path.open("wb") as handle:
                            for chunk in response.iter_bytes():
                                if chunk:
                                    handle.write(chunk)
                    _log_stderr(f"Downloaded source archive from {candidate_url}; extracting to {destination}")
                    _safe_extract_zip(archive_path, destination)
                    return destination
                except Exception as exc:
                    last_error = f"{candidate_url}: {exc}"
                    continue
    finally:
        archive_path.unlink(missing_ok=True)

    raise RuntimeError(f"Failed to download source archive for {url} ({last_error}). {_git_install_hint()}")


def clone_or_update(url: str, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    git_exe = find_git()
    if (destination / ".git").exists():
        if git_exe is None:
            _log_stderr(f"git not found; keeping existing source tree in {destination}")
            return destination
        status = subprocess.run(
            [git_exe, "-C", str(destination), "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            **subprocess_no_window_kwargs(),
        )
        if status.stdout.strip():
            _log_stderr(f"Keeping local downstream patches in {destination}; skipping git pull")
        else:
            subprocess.run([git_exe, "-C", str(destination), "pull", "--ff-only"], check=True, **subprocess_no_window_kwargs())
    elif not destination.exists() or not any(destination.iterdir()):
        if git_exe is not None:
            _log_stderr(f"+ {git_exe} clone --depth 1 {url} {destination}")
            subprocess.run(
                [git_exe, "clone", "-c", "core.autocrlf=false", "--depth", "1", url, str(destination)],
                check=True,
                env=utf8_subprocess_env(),
                **subprocess_no_window_kwargs(),
            )
        else:
            _log_stderr(f"git not found; downloading source archive for {url}...")
            return _download_github_zip(url, destination)
    return destination


def download_hf(repo_id: str, local_dir: Path, endpoint: str | None = None) -> Path:
    """Download model weights with Hugging Face mirror support.

    Set `HF_ENDPOINT` (for example https://hf-mirror.com) or pass `endpoint`; no API key
    is needed for public SoulX-Singer artifacts.
    """
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise EngineUnavailable("huggingface-hub is required to download model weights") from exc
    local_dir.mkdir(parents=True, exist_ok=True)
    effective_endpoint = (
        (str(endpoint).strip() if endpoint else "")
        or (os.environ.get("HF_ENDPOINT") or "").strip()
        or None
    )
    kwargs: dict[str, object] = {
        "repo_id": repo_id,
        "local_dir": str(local_dir),
    }
    try:
        sig = inspect.signature(snapshot_download)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        params = {}
        has_var_kw = True
    if "local_dir_use_symlinks" in params:
        kwargs["local_dir_use_symlinks"] = False
    if effective_endpoint and ("endpoint" in params or has_var_kw):
        kwargs["endpoint"] = effective_endpoint
    snapshot_download(**kwargs)
    return local_dir


def ensure_soulx_source(root: Path | None = None) -> Path:
    root = root or external_dir()
    return clone_or_update(SOULX_REPO, root / "SoulX-Singer")


def ensure_acestep_source(root: Path | None = None) -> Path:
    root = root or external_dir()
    return clone_or_update(ACESTEP_REPO, root / "ACE-Step-1.5")


def ensure_engine_sources(root: Path | None = None) -> tuple[Path, Path]:
    root = root or external_dir()
    soulx = ensure_soulx_source(root)
    acestep = ensure_acestep_source(root)
    return soulx, acestep


def sync_acestep_model_code(acestep_repo: Path) -> list[str]:
    """Mirror ACE-Step's own downloader contract: checkpoint Python code must match source."""
    synced = []
    variants = {"acestep-v15-base": "base", "acestep-v15-turbo": "turbo"}
    checkpoints = acestep_repo / "checkpoints"
    for directory, variant in variants.items():
        source_dir = acestep_repo / "acestep/models" / variant
        target_dir = checkpoints / directory
        if not source_dir.exists() or not target_dir.exists():
            continue
        for source in source_dir.glob("*.py"):
            if source.name == "__init__.py":
                continue
            shutil.copy2(source, target_dir / source.name)
            synced.append(f"{directory}/{source.name}")
    return synced
