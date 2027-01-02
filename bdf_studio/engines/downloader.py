from __future__ import annotations

import importlib.metadata
import inspect
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlparse

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None  # type: ignore[assignment]

from bdf_studio.core.engine_env import external_dir as _resolve_external_dir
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
    return _resolve_external_dir()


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
_MAX_SOURCE_ZIP_RATIO = 100.0
_MIN_RATIO_CHECK_BYTES = 1024 * 1024
_MAX_SOURCE_ZIP_DOWNLOAD_BYTES = 512 * 1024 * 1024
_MAX_DOWNLOAD_REDIRECTS = 5
_ALLOWED_GITHUB_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "raw.githubusercontent.com",
    }
)
_GIT_STATUS_TIMEOUT_S = 30.0
_GIT_PULL_TIMEOUT_S = 120.0
_GIT_CLONE_TIMEOUT_S = 300.0


def _validate_github_download_url(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme.lower() != "https" or host not in _ALLOWED_GITHUB_DOWNLOAD_HOSTS:
        raise ValueError(f"Blocked untrusted archive redirect or host: {host or '<empty>'}")
    if parsed.username or parsed.password:
        raise ValueError("Blocked archive URL with embedded credentials")
    return str(url).strip()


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
                if info.file_size > _MIN_RATIO_CHECK_BYTES and (
                    info.compress_size <= 0 or (info.file_size / info.compress_size) > _MAX_SOURCE_ZIP_RATIO
                ):
                    raise ValueError(
                        f"ZIP entry exceeds safe compression ratio ({_MAX_SOURCE_ZIP_RATIO:.0f}x): {info.filename!r}"
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                entry_written = 0
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        entry_written += len(chunk)
                        total_written += len(chunk)
                        if total_written > _MAX_SOURCE_ZIP_BYTES:
                            raise ValueError("ZIP archive exceeds uncompressed size limit")
                        if entry_written > _MIN_RATIO_CHECK_BYTES and (
                            info.compress_size <= 0 or (entry_written / info.compress_size) > _MAX_SOURCE_ZIP_RATIO
                        ):
                            raise ValueError(
                                f"ZIP entry exceeds safe compression ratio ({_MAX_SOURCE_ZIP_RATIO:.0f}x): {info.filename!r}"
                            )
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
    client_mod = httpx
    if client_mod is None:
        import httpx as client_mod

    candidates = _github_zip_urls(url)
    if not candidates:
        raise RuntimeError(f"Cannot fetch {url} without git installed. {_git_install_hint()}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{destination.name}-", suffix=".zip", dir=destination.parent)
    os.close(fd)
    archive_path = Path(tmp_name)
    last_error: str = "no archive candidates succeeded"

    try:
        timeout = client_mod.Timeout(30.0, read=120.0)
        with client_mod.Client(follow_redirects=False, timeout=timeout) as client:
            for candidate_url in candidates:
                try:
                    current_url = _validate_github_download_url(candidate_url)
                    downloaded = False
                    for _ in range(_MAX_DOWNLOAD_REDIRECTS + 1):
                        with client.stream("GET", current_url) as response:
                            if response.status_code in {301, 302, 303, 307, 308}:
                                location = response.headers.get("location")
                                if not location:
                                    raise ValueError("archive redirect missing Location header")
                                current_url = _validate_github_download_url(urljoin(current_url, location))
                                continue
                            if response.status_code != 200:
                                last_error = f"HTTP {response.status_code} from {current_url}"
                                break
                            written = 0
                            with archive_path.open("wb") as handle:
                                for chunk in response.iter_bytes():
                                    if not chunk:
                                        continue
                                    written += len(chunk)
                                    if written > _MAX_SOURCE_ZIP_DOWNLOAD_BYTES:
                                        raise ValueError(
                                            f"source archive exceeds download size limit ({_MAX_SOURCE_ZIP_DOWNLOAD_BYTES} bytes)"
                                        )
                                    handle.write(chunk)
                            downloaded = True
                            break
                    else:
                        raise ValueError("source archive exceeded maximum redirects")
                    if not downloaded:
                        continue
                    _log_stderr(f"Downloaded source archive from {current_url}; extracting to {destination}")
                    _safe_extract_zip(archive_path, destination)
                    return destination
                except Exception as exc:
                    last_error = f"{candidate_url}: {exc}"
                    continue
    finally:
        archive_path.unlink(missing_ok=True)

    raise RuntimeError(f"Failed to download source archive for {url} ({last_error}). {_git_install_hint()}")


def _discard_partial_clone(destination: Path) -> None:
    """Remove a checkout left behind by a killed `git clone` so the next run starts clean."""

    def _clear_readonly(func, path, _exc_info):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            _log_stderr(f"could not remove partial clone file {path}; delete {destination} manually")

    if destination.exists():
        # Python 3.12 renamed `onerror` to `onexc`; both pass (function, path, error).
        handler = "onexc" if sys.version_info >= (3, 12) else "onerror"
        shutil.rmtree(destination, **{handler: _clear_readonly})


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
            timeout=_GIT_STATUS_TIMEOUT_S,
            **subprocess_no_window_kwargs(),
        )
        if status.stdout.strip():
            _log_stderr(f"Keeping local downstream patches in {destination}; skipping git pull")
        else:
            subprocess.run(
                [git_exe, "-C", str(destination), "pull", "--ff-only"],
                check=True,
                timeout=_GIT_PULL_TIMEOUT_S,
                **subprocess_no_window_kwargs(),
            )
    elif not destination.exists() or not any(destination.iterdir()):
        if git_exe is not None:
            _log_stderr(f"+ {git_exe} clone --depth 1 {url} {destination}")
            try:
                subprocess.run(
                    [git_exe, "clone", "-c", "core.autocrlf=false", "--depth", "1", url, str(destination)],
                    check=True,
                    env=utf8_subprocess_env(),
                    timeout=_GIT_CLONE_TIMEOUT_S,
                    **subprocess_no_window_kwargs(),
                )
            except subprocess.TimeoutExpired:
                # The destination was missing or empty before this call, so nothing of the user's is lost.
                _discard_partial_clone(destination)
                raise
        else:
            _log_stderr(f"git not found; downloading source archive for {url}...")
            return _download_github_zip(url, destination)
    return destination


def _patch_transformers_hf_hub_2x() -> None:
    """Wrap transformers<5 ``list_repo_templates`` to catch HF Hub 2.x httpx2 404/network errors."""
    try:
        from huggingface_hub.errors import (  # type: ignore
            EntryNotFoundError,
            GatedRepoError,
            HfHubHTTPError,
            OfflineModeIsEnabled,
            RepositoryNotFoundError,
            RevisionNotFoundError,
        )
    except Exception:
        return
    try:
        import transformers.utils.hub as tf_hub  # type: ignore
    except Exception:
        return
    orig_fn = getattr(tf_hub, "list_repo_templates", None)
    if orig_fn is None or getattr(orig_fn, "_bdf_hf2_patched", False):
        return

    def _compat_list_repo_templates(*args: Any, **kwargs: Any) -> list[str]:
        try:
            return orig_fn(*args, **kwargs)
        except (GatedRepoError, RepositoryNotFoundError, RevisionNotFoundError):
            raise
        except (EntryNotFoundError, HfHubHTTPError, OfflineModeIsEnabled):
            if kwargs.get("local_files_only"):
                return []
            try:
                return orig_fn(*args, **{**kwargs, "local_files_only": True})
            except Exception:
                return []

    _compat_list_repo_templates._bdf_hf2_patched = True  # type: ignore[attr-defined]
    tf_hub.list_repo_templates = _compat_list_repo_templates
    tf_utils = sys.modules.get("transformers.utils")
    if tf_utils is not None and hasattr(tf_utils, "list_repo_templates"):
        tf_utils.list_repo_templates = _compat_list_repo_templates
    try:
        import transformers.tokenization_utils_base as tok_mod  # type: ignore

        if hasattr(tok_mod, "list_repo_templates"):
            tok_mod.list_repo_templates = _compat_list_repo_templates
    except Exception:
        tok_mod = sys.modules.get("transformers.tokenization_utils_base")
        if tok_mod is not None and hasattr(tok_mod, "list_repo_templates"):
            tok_mod.list_repo_templates = _compat_list_repo_templates


def ensure_huggingface_hub_compat() -> None:
    """Bridge huggingface-hub>=2.0 environments for transformers<5.0 callers such as SoulX, ACE-Step, and Piper ZH."""
    try:
        import huggingface_hub  # type: ignore
    except ImportError:
        return
    if not hasattr(huggingface_hub, "is_offline_mode"):
        constants = getattr(huggingface_hub, "constants", None)
        huggingface_hub.is_offline_mode = lambda: bool(getattr(constants, "HF_HUB_OFFLINE", False))
    try:
        hf_ver = importlib.metadata.version("huggingface-hub")
        hf_major = int(hf_ver.split(".", 1)[0])
    except Exception:
        return
    if hf_major < 1:
        return
    try:
        tf_ver = importlib.metadata.version("transformers")
        tf_major = int(tf_ver.split(".", 1)[0])
    except Exception:
        return
    if tf_major >= 5:
        return
    if "transformers" not in sys.modules:
        orig_version = importlib.metadata.version

        def _compat_version(distribution_name: str) -> str:
            if distribution_name in {"huggingface-hub", "huggingface_hub"}:
                return "0.36.0"
            return orig_version(distribution_name)

        importlib.metadata.version = _compat_version
        try:
            import transformers  # noqa: F401
        except Exception:
            pass
        finally:
            importlib.metadata.version = orig_version
    _patch_transformers_hf_hub_2x()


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
