"""Persistent AI engine environment, model directory, and subprocess isolation helpers."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bdf_studio.core.platform_utils import (
    atomic_write_text,
    env_get,
    is_absolute_filesystem_path,
    is_windows,
    read_text_shared,
    strip_windows_verbatim_prefix,
    subprocess_no_window_kwargs,
    utf8_subprocess_env,
)

logger = logging.getLogger(__name__)

ENV_RUNTIME_MODE = "BDF_STUDIO_RUNTIME_MODE"
ENV_AI_ROOT = "BDF_STUDIO_AI_ROOT"
ENV_EXTERNAL_DIR = "BDF_STUDIO_EXTERNAL_DIR"
ENV_ENGINE_ENV_DIR = "BDF_STUDIO_ENGINE_ENV_DIR"

ENGINE_ABI_VERSION = 1
ENGINE_MANIFEST_SCHEMA_VERSION = 1
ENGINE_MANIFEST_FILENAME = "bdf_engine_env.json"
ENGINE_SETTINGS_FILENAME = "engine_settings.json"

REPO_ROOT = Path(__file__).resolve().parents[2]
_SETTINGS_LOCK = threading.RLock()
_PROBE_LOCK = threading.RLock()
_PROBE_CACHE: dict[str, tuple[tuple[str, int, int], dict[str, Any]]] = {}
_TORCH_CAP_CACHE: dict[str, tuple[tuple[str, int, int], tuple[int | None, bool]]] = {}

_ENGINE_PROBE_MODULES = (
    "torch",
    "librosa",
    "beartype",
    "rotary_embedding_torch",
    "loralib",
    "ml_collections",
    "omegaconf",
    "transformers",
    "ToJyutping",
    "g2pM",
    "g2p_en",
    "funasr",
    "nemo",
    "pyworld",
    "parselmouth",
    "pretty_midi",
    "mido",
    "webrtcvad",
    "toml",
    "diffusers",
    "loguru",
    "accelerate",
    "diskcache",
    "vector_quantize_pytorch",
    "torchao",
    "torchcodec",
    "typer",
    "pytorch_wavelets",
    "pywt",
    "safetensors",
    "demucs",
    "faster_whisper",
    "ctranslate2",
    "unicode_rbnf",
    "sentence_stream",
    "g2pw",
    "piper_tts",
)

_SITE_PACKAGES_KEEP_PREFIXES = (
    "pip",
    "setuptools",
    "wheel",
    "_distutils_hack",
    "distutils-precedence.pth",
)


def _clean_path_str(value: Path | str) -> str:
    return strip_windows_verbatim_prefix(str(value))


def _resolve_data_dir(data_dir: Path | str | None = None) -> Path:
    if data_dir is not None:
        return Path(_clean_path_str(data_dir)).expanduser().resolve()
    raw = env_get("BDF_STUDIO_DATA_DIR")
    base = Path(raw) if raw else (REPO_ROOT / "data")
    return Path(_clean_path_str(base)).expanduser().resolve()


def _norm_path_key(path: Path | str) -> str:
    try:
        resolved = Path(_clean_path_str(path)).expanduser().resolve(strict=False)
    except OSError:
        resolved = Path(_clean_path_str(path))
    text = str(resolved).rstrip("\\/")
    return os.path.normcase(text) if is_windows() else text


def python_minor_tag() -> str:
    return f"py{sys.version_info.major}{sys.version_info.minor}"


def python_minor_version_str() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def is_bundled_runtime() -> bool:
    return str(env_get(ENV_RUNTIME_MODE, "") or "").strip().lower() == "bundled"


def engine_settings_path(data_dir: Path | str | None = None) -> Path:
    return _resolve_data_dir(data_dir) / ENGINE_SETTINGS_FILENAME


def default_ai_root(data_dir: Path | str | None = None) -> Path:
    return _resolve_data_dir(data_dir) / "ai"


def _read_raw_settings(data_dir: Path | str | None = None) -> dict[str, str]:
    path = engine_settings_path(data_dir)
    if not path.is_file():
        return {"ai_root": "", "previous_ai_root": ""}
    try:
        payload = json.loads(read_text_shared(path, encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {"ai_root": "", "previous_ai_root": ""}
    if not isinstance(payload, dict):
        return {"ai_root": "", "previous_ai_root": ""}
    return {
        "ai_root": str(payload.get("ai_root") or "").strip(),
        "previous_ai_root": str(payload.get("previous_ai_root") or "").strip(),
    }


def _write_raw_settings(settings: dict[str, str], data_dir: Path | str | None = None) -> None:
    path = engine_settings_path(data_dir)
    payload = {
        "ai_root": str(settings.get("ai_root") or "").strip(),
        "previous_ai_root": str(settings.get("previous_ai_root") or "").strip(),
    }
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _python_exe_in_dir(env_dir: Path) -> Path:
    if is_windows():
        return env_dir / "python.exe"
    return env_dir / "bin" / "python3"


def _has_nonempty_external_subdir(ext_dir: Path) -> bool:
    if not ext_dir.is_dir():
        return False
    try:
        for child in ext_dir.iterdir():
            if child.name.startswith("."):
                continue
            if child.is_dir():
                try:
                    if any(child.iterdir()):
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def has_installed_ai_content(root: Path | str) -> bool:
    """Return True when an AI root directory holds an engine environment or downloaded models."""
    text = str(root or "").strip()
    if not text:
        return False
    base = Path(_clean_path_str(text)).expanduser()
    if not base.is_dir():
        return False
    env_dir = base / "envs" / python_minor_tag()
    if _python_exe_in_dir(env_dir).is_file() or (env_dir / ENGINE_MANIFEST_FILENAME).is_file():
        return True
    if _has_nonempty_external_subdir(base / "external"):
        return True
    return False


def _cleanup_previous_ai_root_locked(
    settings: dict[str, str],
    current_root: Path,
    data_dir: Path | str | None = None,
) -> tuple[dict[str, str], bool]:
    prev_raw = str(settings.get("previous_ai_root") or "").strip()
    if not prev_raw:
        return settings, False
    prev_path = Path(_clean_path_str(prev_raw)).expanduser()
    should_clear = (
        has_installed_ai_content(current_root)
        or _norm_path_key(current_root) == _norm_path_key(prev_path)
        or not has_installed_ai_content(prev_path)
    )
    if not should_clear:
        return settings, False
    updated = {**settings, "previous_ai_root": ""}
    try:
        _write_raw_settings(updated, data_dir)
    except OSError:
        logger.debug("Could not clear stale previous_ai_root in engine_settings.json", exc_info=True)
    return updated, True


def get_engine_settings(data_dir: Path | str | None = None) -> dict[str, Any]:
    """Read engine settings and prune stale ``previous_ai_root`` automatically."""
    with _SETTINGS_LOCK:
        settings = _read_raw_settings(data_dir)
        explicit_ai = str(env_get(ENV_AI_ROOT, "") or "").strip()
        if explicit_ai:
            current_root = Path(_clean_path_str(explicit_ai)).expanduser().resolve(strict=False)
        elif settings["ai_root"]:
            current_root = Path(_clean_path_str(settings["ai_root"])).expanduser().resolve(strict=False)
        else:
            current_root = default_ai_root(data_dir)
        settings, _cleared = _cleanup_previous_ai_root_locked(settings, current_root, data_dir)
        prev_root = str(settings.get("previous_ai_root") or "").strip()
        prev_has_files = bool(prev_root) and has_installed_ai_content(prev_root)
        return {
            "ai_root": str(current_root),
            "default_ai_root": str(default_ai_root(data_dir)),
            "is_default_ai_root": _norm_path_key(current_root) == _norm_path_key(default_ai_root(data_dir)),
            "previous_ai_root": prev_root if prev_has_files else "",
            "previous_ai_root_has_files": prev_has_files,
            "has_installed_content": has_installed_ai_content(current_root),
        }


def _validate_ai_root_candidate(raw_path: str, data_dir: Path | str | None = None) -> Path:
    text = str(raw_path or "").strip()
    if not text:
        raise ValueError("ai_root must not be empty")
    if any(ch in text for ch in ("\0", "\r", "\n")):
        raise ValueError("ai_root contains invalid control characters")
    if not is_absolute_filesystem_path(text):
        raise ValueError("ai_root must be an absolute directory path")
    candidate = Path(_clean_path_str(text)).expanduser().resolve(strict=False)
    if candidate.parent == candidate:
        raise ValueError("ai_root cannot be a filesystem or drive root directory")
    if candidate.exists() and not candidate.is_dir():
        raise ValueError("ai_root must point to a directory, not a file")
    if is_bundled_runtime():
        runtime_dir = REPO_ROOT.parent.resolve(strict=False)
        forbidden_dirs = [runtime_dir]
        if runtime_dir.name.lower() == "runtime" and len(REPO_ROOT.parents) > 2:
            resources_dir = REPO_ROOT.parents[1].resolve(strict=False)
            forbidden_dirs.append(resources_dir)
            if resources_dir.name.lower() == "resources":
                forbidden_dirs.append(REPO_ROOT.parents[2].resolve(strict=False))
        for forbidden in forbidden_dirs:
            if forbidden.parent == forbidden:
                continue
            if candidate == forbidden or candidate.is_relative_to(forbidden):
                raise ValueError("ai_root cannot be placed inside the application installation or runtime directory")
    if is_windows():
        norm = _norm_path_key(candidate)
        for env_name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)"):
            sys_dir = os.environ.get(env_name, "").strip()
            if not sys_dir:
                continue
            sys_norm = _norm_path_key(sys_dir)
            if norm == sys_norm or (env_name == "SystemRoot" and norm.startswith(sys_norm + os.sep)):
                raise ValueError("ai_root cannot point to a protected Windows system directory")
    return candidate


def update_ai_root_setting(
    new_root: str | Path | None = None,
    *,
    data_dir: Path | str | None = None,
    reset: bool = False,
) -> dict[str, Any]:
    """Update ``ai_root`` using the persistent ``previous_ai_root`` migration-hint rules."""
    with _SETTINGS_LOCK:
        settings = _read_raw_settings(data_dir)
        default_root = default_ai_root(data_dir)
        old_root = (
            Path(_clean_path_str(settings["ai_root"])).expanduser().resolve(strict=False)
            if settings["ai_root"]
            else default_root
        )
        target = default_root if reset else _validate_ai_root_candidate(str(new_root or ""), data_dir)
        if not reset:
            target.mkdir(parents=True, exist_ok=True)

        old_key = _norm_path_key(old_root)
        target_key = _norm_path_key(target)
        prev_saved = str(settings.get("previous_ai_root") or "").strip()

        if old_key != target_key:
            if has_installed_ai_content(target):
                new_prev = ""
            elif has_installed_ai_content(old_root):
                new_prev = str(old_root)
            elif (
                prev_saved
                and _norm_path_key(prev_saved) != target_key
                and has_installed_ai_content(prev_saved)
            ):
                new_prev = prev_saved
            else:
                new_prev = ""
        else:
            new_prev = prev_saved

        updated = {
            "ai_root": "" if _norm_path_key(target) == _norm_path_key(default_root) else str(target),
            "previous_ai_root": new_prev,
        }
        updated, _cleared = _cleanup_previous_ai_root_locked(updated, target, data_dir)
        _write_raw_settings(updated, data_dir)

    invalidate_engine_env_cache()
    return get_engine_settings(data_dir)


def ai_root_dir(data_dir: Path | str | None = None) -> Path:
    explicit = str(env_get(ENV_AI_ROOT, "") or "").strip()
    if explicit:
        return Path(_clean_path_str(explicit)).expanduser().resolve(strict=False)
    settings = _read_raw_settings(data_dir)
    if settings["ai_root"]:
        return Path(_clean_path_str(settings["ai_root"])).expanduser().resolve(strict=False)
    return default_ai_root(data_dir)


def external_dir(data_dir: Path | str | None = None) -> Path:
    explicit = str(env_get(ENV_EXTERNAL_DIR, "") or "").strip()
    if explicit:
        return Path(_clean_path_str(explicit)).expanduser().resolve(strict=False)
    if is_bundled_runtime() or str(env_get(ENV_AI_ROOT, "") or "").strip():
        return ai_root_dir(data_dir) / "external"
    return (REPO_ROOT / "external").resolve(strict=False)


def engine_env_dir(data_dir: Path | str | None = None) -> Path:
    explicit = str(env_get(ENV_ENGINE_ENV_DIR, "") or "").strip()
    if explicit:
        return Path(_clean_path_str(explicit)).expanduser().resolve(strict=False)
    if is_bundled_runtime() or str(env_get(ENV_AI_ROOT, "") or "").strip():
        return ai_root_dir(data_dir) / "envs" / python_minor_tag()
    return Path(_clean_path_str(sys.executable)).expanduser().resolve(strict=False).parent


def engine_cache_dir(data_dir: Path | str | None = None) -> Path:
    return ai_root_dir(data_dir) / "cache"


def engine_manifest_path(data_dir: Path | str | None = None) -> Path:
    return engine_env_dir(data_dir) / ENGINE_MANIFEST_FILENAME


def engine_python_executable(data_dir: Path | str | None = None) -> str:
    explicit_env = str(env_get(ENV_ENGINE_ENV_DIR, "") or "").strip()
    if is_bundled_runtime() or explicit_env or str(env_get(ENV_AI_ROOT, "") or "").strip():
        candidate = _python_exe_in_dir(engine_env_dir(data_dir))
        if candidate.is_file():
            return _clean_path_str(candidate)
    return _clean_path_str(sys.executable)


def is_isolated_engine_python(data_dir: Path | str | None = None) -> bool:
    engine_py = engine_python_executable(data_dir)
    return _norm_path_key(engine_py) != _norm_path_key(sys.executable)


def has_isolated_engine_dir(data_dir: Path | str | None = None) -> bool:
    if not (is_bundled_runtime() or str(env_get(ENV_ENGINE_ENV_DIR, "") or "").strip() or str(env_get(ENV_AI_ROOT, "") or "").strip()):
        return False
    return _python_exe_in_dir(engine_env_dir(data_dir)).is_file()


def read_engine_manifest(env_dir: Path | str | None = None, *, data_dir: Path | str | None = None) -> dict[str, Any] | None:
    base = Path(_clean_path_str(env_dir)).expanduser() if env_dir is not None else engine_env_dir(data_dir)
    path = base / ENGINE_MANIFEST_FILENAME
    if not path.is_file():
        return None
    try:
        payload = json.loads(read_text_shared(path, encoding="utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def write_engine_manifest(
    env_dir: Path | str,
    *,
    profile: str,
    gpu_backend: str,
    app_version: str = "",
    engine_abi: int = ENGINE_ABI_VERSION,
    filename: str = ENGINE_MANIFEST_FILENAME,
) -> Path:
    base = Path(_clean_path_str(env_dir)).expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    target = base / (str(filename or ENGINE_MANIFEST_FILENAME).strip() or ENGINE_MANIFEST_FILENAME)
    existing: dict[str, Any] | None = None
    if target.is_file():
        try:
            loaded = json.loads(read_text_shared(target, encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError, TypeError):
            existing = None
    elif target.name == ENGINE_MANIFEST_FILENAME:
        existing = read_engine_manifest(base)
    normalized_profile = str(profile or "vocal").strip().lower()
    if existing and str(existing.get("profile") or "").strip().lower() == "full" and normalized_profile == "vocal":
        normalized_profile = "full"
    payload = {
        "schema_version": ENGINE_MANIFEST_SCHEMA_VERSION,
        "engine_abi": int(engine_abi),
        "python_major_minor": python_minor_version_str(),
        "profile": normalized_profile,
        "gpu_backend": str(gpu_backend or "cpu").strip().lower(),
        "app_version": str(app_version or "").strip(),
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    atomic_write_text(target, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    invalidate_engine_env_cache()
    return target


def _keep_in_site_packages(entry_name: str) -> bool:
    lower = entry_name.lower()
    for prefix in _SITE_PACKAGES_KEEP_PREFIXES:
        if lower == prefix or lower.startswith(f"{prefix}-") or lower.startswith(f"{prefix}_") or lower.startswith(f"{prefix}."):
            return True
    return False


def _keep_in_scripts_dir(entry_name: str) -> bool:
    lower = entry_name.lower()
    return lower == "pip" or lower.startswith(("pip.", "pip3", "wheel"))


def _copy_interpreter_tree(src_root: Path, dst_root: Path) -> None:
    src_resolved = src_root.resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    for dirpath, dirnames, filenames in os.walk(src_resolved):
        cur = Path(dirpath)
        rel = cur.relative_to(src_resolved)
        rel_parts_lower = tuple(part.lower() for part in rel.parts)
        is_site_packages_root = rel_parts_lower in {("lib", "site-packages"), ("lib", f"python{python_minor_version_str()}", "site-packages")}
        is_scripts_root = rel_parts_lower == ("scripts",)
        dirnames[:] = [
            name
            for name in dirnames
            if name != "__pycache__"
            and (not is_site_packages_root or _keep_in_site_packages(name))
            and not is_scripts_root
        ]
        target_dir = dst_root / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            if filename.endswith((".pyc", ".pyo")):
                continue
            if is_site_packages_root and not _keep_in_site_packages(filename):
                continue
            if is_scripts_root and not _keep_in_scripts_dir(filename):
                continue
            src_file = cur / filename
            dst_file = target_dir / filename
            shutil.copy2(src_file, dst_file)


def ensure_engine_python_env(
    target_dir: Path | str | None = None,
    *,
    data_dir: Path | str | None = None,
    source_python_root: Path | str | None = None,
) -> Path:
    """Create a self-contained Python interpreter directory decoupled from ``resources/runtime``."""
    target = (
        Path(_clean_path_str(target_dir)).expanduser().resolve(strict=False)
        if target_dir is not None
        else engine_env_dir(data_dir)
    )
    target_py = _python_exe_in_dir(target)
    if target_py.is_file():
        return target_py

    src_root = (
        Path(_clean_path_str(source_python_root)).expanduser().resolve()
        if source_python_root is not None
        else Path(_clean_path_str(sys.executable)).expanduser().resolve().parent
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    backup_dir: Path | None = None
    try:
        _copy_interpreter_tree(src_root, tmp_dir)
        tmp_py = _python_exe_in_dir(tmp_dir)
        if not tmp_py.is_file():
            raise RuntimeError(f"Copied interpreter is missing executable at {tmp_py}")

        check_pip = subprocess.run(
            [str(tmp_py), "-c", "import pip"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=utf8_subprocess_env(),
            timeout=30,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        if check_pip.returncode != 0:
            subprocess.run(
                [str(tmp_py), "-m", "ensurepip", "--upgrade", "--default-pip"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=utf8_subprocess_env(),
                timeout=120,
                check=True,
                **subprocess_no_window_kwargs(),
            )

        verify = subprocess.run(
            [str(tmp_py), "-c", "import sys; print(sys.executable)"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=utf8_subprocess_env(),
            timeout=20,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        if verify.returncode != 0:
            detail = (verify.stderr or verify.stdout or "unknown error").strip()[-500:]
            raise RuntimeError(f"Isolated Python interpreter verification failed: {detail}")

        if target.exists():
            backup_dir = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.bak"
            target.rename(backup_dir)
        tmp_dir.rename(target)
        if backup_dir is not None:
            shutil.rmtree(backup_dir, ignore_errors=True)
            backup_dir = None
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if backup_dir is not None and backup_dir.exists() and not target.exists():
            try:
                backup_dir.rename(target)
            except OSError:
                pass
        raise

    invalidate_engine_env_cache()
    return _python_exe_in_dir(target)


def apply_cache_env(env: dict[str, str], *, data_dir: Path | str | None = None, cache_root: Path | None = None) -> dict[str, str]:
    """Point pip, Hugging Face, and PyTorch download caches inside ``<ai_root>/cache``."""
    base = cache_root if cache_root is not None else engine_cache_dir(data_dir)
    pip_dir = base / "pip"
    hf_dir = base / "hf"
    torch_dir = base / "torch"
    for folder in (pip_dir, hf_dir, torch_dir):
        folder.mkdir(parents=True, exist_ok=True)
    env["PIP_CACHE_DIR"] = _clean_path_str(pip_dir)
    env["HF_HOME"] = _clean_path_str(hf_dir)
    env["TORCH_HOME"] = _clean_path_str(torch_dir)
    return env


def engine_subprocess_env(
    extra_paths: tuple[str | Path, ...] | list[str | Path] = (),
    *,
    base_env: dict[str, str] | None = None,
    include_cache_dirs: bool = False,
    data_dir: Path | str | None = None,
) -> dict[str, str]:
    """Build subprocess environment with ``app_root`` at the front of ``PYTHONPATH``."""
    env = utf8_subprocess_env(base_env)
    env.pop("PYTHONHOME", None)
    env["PYTHONNOUSERSITE"] = "1"
    app_root = _clean_path_str(REPO_ROOT)
    compat_site = _clean_path_str(REPO_ROOT / "bdf_studio" / "_hf_compat_site")
    parts: list[str] = []
    for raw in (*extra_paths, app_root, compat_site):
        cleaned = _clean_path_str(raw)
        if cleaned and cleaned not in parts:
            parts.append(cleaned)
    existing = env.get("PYTHONPATH", "")
    if existing:
        for item in existing.split(os.pathsep):
            cleaned = _clean_path_str(item)
            if cleaned and cleaned not in parts:
                parts.append(cleaned)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    if include_cache_dirs and (is_bundled_runtime() or str(env_get(ENV_AI_ROOT, "") or "").strip()):
        try:
            apply_cache_env(env, data_dir=data_dir)
        except OSError:
            logger.debug("Could not initialize AI cache subdirectories", exc_info=True)
    return env


def _build_in_process_probe_payload() -> dict[str, Any]:
    modules: dict[str, bool] = {}
    for mod in _ENGINE_PROBE_MODULES:
        try:
            modules[mod] = importlib.util.find_spec(mod) is not None
        except (ImportError, AttributeError, ValueError):
            modules[mod] = False

    torch_info = _inspect_torch_metadata_in_process()
    ort_info = _inspect_ort_in_process()
    ct2_cuda_missing = _missing_ct2_cuda_modules_in_process() if modules.get("faster_whisper") else []
    return {
        "modules": modules,
        "torch": torch_info,
        "onnxruntime": ort_info,
        "ctranslate2_cuda_missing": ct2_cuda_missing,
    }


def _inspect_torch_metadata_in_process() -> dict[str, Any]:
    loaded = sys.modules.get("torch")
    if loaded is not None:
        version = getattr(loaded, "__version__", None)
        cuda_ver = getattr(getattr(loaded, "version", None), "cuda", None)
        hip_ver = getattr(getattr(loaded, "version", None), "hip", None)
        return {
            "installed": True,
            "version": str(version) if version else None,
            "cuda_version": str(cuda_ver) if cuda_ver else None,
            "hip_version": str(hip_ver) if hip_ver else None,
            "cuda_available": None,
            "device_capability": None,
        }
    try:
        spec = importlib.util.find_spec("torch")
    except (ImportError, AttributeError, ValueError):
        spec = None
    if spec is None:
        return {
            "installed": False,
            "version": None,
            "cuda_version": None,
            "hip_version": None,
            "cuda_available": False,
            "device_capability": None,
        }
    try:
        version = importlib.metadata.version("torch")
    except importlib.metadata.PackageNotFoundError:
        version = None
    cuda_ver: str | None = None
    hip_ver: str | None = None
    origin = getattr(spec, "origin", None)
    if origin:
        version_py = Path(origin).with_name("version.py")
        try:
            text = version_py.read_text(encoding="utf-8")
        except OSError:
            text = ""
        m_ver = re.search(r"^__version__\s*=\s*['\"]([^'\"]+)", text, re.M)
        m_cuda = re.search(r"^cuda(?::[^=]+)?=\s*['\"]([^'\"]+)", text, re.M)
        m_hip = re.search(r"^hip(?::[^=]+)?=\s*['\"]([^'\"]+)", text, re.M)
        if m_ver:
            version = m_ver.group(1)
        if m_cuda:
            cuda_ver = m_cuda.group(1)
        if m_hip:
            hip_ver = m_hip.group(1)
    if version and not cuda_ver:
        match = re.search(r"\+cu(\d+)", version)
        if match:
            digits = match.group(1)
            cuda_ver = f"{digits[:-1]}.{digits[-1]}" if len(digits) >= 2 else digits
    if version and not hip_ver:
        match = re.search(r"\+rocm(\d+(?:\.\d+)*)", version)
        if match:
            hip_ver = match.group(1)
    return {
        "installed": True,
        "version": str(version) if version else None,
        "cuda_version": str(cuda_ver) if cuda_ver else None,
        "hip_version": str(hip_ver) if hip_ver else None,
        "cuda_available": None,
        "device_capability": None,
    }


def _inspect_ort_in_process() -> dict[str, Any]:
    def _has_dist(name: str) -> bool:
        try:
            importlib.metadata.version(name)
            return True
        except Exception:
            return False

    has_cpu = _has_dist("onnxruntime")
    has_gpu = _has_dist("onnxruntime-gpu")
    has_dml = _has_dist("onnxruntime-directml")
    providers: list[str] = []
    try:
        has_mod = importlib.util.find_spec("onnxruntime") is not None
    except (ImportError, AttributeError, ValueError):
        has_mod = False
    if has_mod:
        try:
            import onnxruntime as ort  # type: ignore

            providers = [str(p) for p in ort.get_available_providers()]
        except Exception:
            providers = []
    if "CUDAExecutionProvider" in providers:
        active_backend = "cuda"
    elif "DmlExecutionProvider" in providers:
        active_backend = "directml"
    elif "ROCMExecutionProvider" in providers:
        active_backend = "rocm"
    else:
        active_backend = "cpu"
    dist_count = int(has_cpu) + int(has_gpu) + int(has_dml)
    return {
        "providers": providers,
        "has_cpu_dist": has_cpu,
        "has_gpu_dist": has_gpu,
        "has_dml_dist": has_dml,
        "package_conflict": dist_count > 1,
        "active_backend": active_backend,
        "gpu_ready": any(
            p in {"CUDAExecutionProvider", "DmlExecutionProvider", "TensorrtExecutionProvider", "ROCMExecutionProvider"}
            for p in providers
        ),
    }


def _missing_ct2_cuda_modules_in_process() -> list[str]:
    missing: list[str] = []
    for mod in ("nvidia.cublas", "nvidia.cudnn"):
        try:
            present = importlib.util.find_spec(mod) is not None
        except (ImportError, AttributeError, ValueError):
            present = False
        if not present:
            missing.append(mod)
    return missing


_SUBPROCESS_PROBE_CODE = f"""
import importlib.metadata, importlib.util, json, re
from pathlib import Path

mods = {list(_ENGINE_PROBE_MODULES)!r}
modules = {{}}
for m in mods:
    try:
        modules[m] = importlib.util.find_spec(m) is not None
    except Exception:
        modules[m] = False

torch_info = {{'installed': False, 'version': None, 'cuda_version': None, 'hip_version': None, 'cuda_available': False, 'device_capability': None}}
if modules.get('torch'):
    ver = None
    cuda_ver = None
    hip_ver = None
    try:
        ver = importlib.metadata.version('torch')
    except Exception:
        pass
    try:
        spec = importlib.util.find_spec('torch')
        origin = getattr(spec, 'origin', None)
        if origin:
            txt = Path(origin).with_name('version.py').read_text(encoding='utf-8')
            mv = re.search(r"^__version__\\s*=\\s*['\\\"]([^'\\\"]+)", txt, re.M)
            mc = re.search(r"^cuda(?::[^=]+)?=\\s*['\\\"]([^'\\\"]+)", txt, re.M)
            mh = re.search(r"^hip(?::[^=]+)?=\\s*['\\\"]([^'\\\"]+)", txt, re.M)
            if mv: ver = mv.group(1)
            if mc: cuda_ver = mc.group(1)
            if mh: hip_ver = mh.group(1)
    except Exception:
        pass
    if ver and not cuda_ver:
        mc = re.search(r"\\+cu(\\d+)", ver)
        if mc:
            d = mc.group(1)
            cuda_ver = f"{{d[:-1]}}.{{d[-1]}}" if len(d) >= 2 else d
    if ver and not hip_ver:
        mh = re.search(r"\\+rocm(\\d+(?:\\.\\d+)*)", ver)
        if mh: hip_ver = mh.group(1)
    torch_info = {{'installed': True, 'version': ver, 'cuda_version': cuda_ver, 'hip_version': hip_ver, 'cuda_available': None, 'device_capability': None}}

def has_dist(name):
    try:
        importlib.metadata.version(name)
        return True
    except Exception:
        return False

has_cpu = has_dist('onnxruntime')
has_gpu = has_dist('onnxruntime-gpu')
has_dml = has_dist('onnxruntime-directml')
providers = []
if importlib.util.find_spec('onnxruntime') is not None:
    try:
        import onnxruntime as ort
        providers = [str(p) for p in ort.get_available_providers()]
    except Exception:
        providers = []
if 'CUDAExecutionProvider' in providers:
    active = 'cuda'
elif 'DmlExecutionProvider' in providers:
    active = 'directml'
elif 'ROCMExecutionProvider' in providers:
    active = 'rocm'
else:
    active = 'cpu'
ort_info = {{
    'providers': providers,
    'has_cpu_dist': has_cpu,
    'has_gpu_dist': has_gpu,
    'has_dml_dist': has_dml,
    'package_conflict': (int(has_cpu) + int(has_gpu) + int(has_dml)) > 1,
    'active_backend': active,
    'gpu_ready': any(p in {{'CUDAExecutionProvider', 'DmlExecutionProvider', 'TensorrtExecutionProvider', 'ROCMExecutionProvider'}} for p in providers),
}}
ct2_missing = []
if modules.get('faster_whisper'):
    for mod in ('nvidia.cublas', 'nvidia.cudnn'):
        try:
            ok = importlib.util.find_spec(mod) is not None
        except Exception:
            ok = False
        if not ok:
            ct2_missing.append(mod)
print(json.dumps({{'modules': modules, 'torch': torch_info, 'onnxruntime': ort_info, 'ctranslate2_cuda_missing': ct2_missing}}))
"""


def _probe_key(engine_py: str, env_dir: Path) -> tuple[str, int, int]:
    manifest = env_dir / ENGINE_MANIFEST_FILENAME
    try:
        manifest_mtime = manifest.stat().st_mtime_ns
    except OSError:
        manifest_mtime = 0
    try:
        py_mtime = Path(engine_py).stat().st_mtime_ns
    except OSError:
        py_mtime = 0
    return (_norm_path_key(engine_py), manifest_mtime, py_mtime)


def invalidate_engine_env_cache() -> None:
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()
        _TORCH_CAP_CACHE.clear()


def evaluate_manifest_compatibility(manifest: dict[str, Any] | None) -> tuple[bool, bool]:
    """Return ``(abi_compatible, needs_upgrade)`` for an isolated engine manifest."""
    if not manifest:
        return True, False
    try:
        abi = int(manifest.get("engine_abi") or 0)
    except (TypeError, ValueError):
        abi = 0
    py_ver = str(manifest.get("python_major_minor") or "").strip()
    compatible = abi == ENGINE_ABI_VERSION and (not py_ver or py_ver == python_minor_version_str())
    return compatible, not compatible


def probe_engine_env(*, force: bool = False, data_dir: Path | str | None = None) -> dict[str, Any]:
    """Inspect packages and manifest for the active engine environment without importing torch."""
    isolated = is_isolated_engine_python(data_dir)
    env_dir = engine_env_dir(data_dir)
    engine_py = engine_python_executable(data_dir)
    manifest = read_engine_manifest(env_dir) if isolated else None
    abi_compatible, needs_upgrade = evaluate_manifest_compatibility(manifest)

    if not isolated:
        inproc_key = (_norm_path_key(engine_py), 0, 0)
        inproc_cache_id = f"inproc:{_norm_path_key(engine_py)}"
        if not force:
            with _PROBE_LOCK:
                cached = _PROBE_CACHE.get(inproc_cache_id)
                if cached is not None and cached[0] == inproc_key:
                    return dict(cached[1])
        payload = _build_in_process_probe_payload()
        result = {
            **payload,
            "isolated": False,
            "python_executable": engine_py,
            "env_dir": str(env_dir),
            "manifest": manifest,
            "abi_compatible": abi_compatible,
            "needs_upgrade": needs_upgrade,
        }
        with _PROBE_LOCK:
            _PROBE_CACHE[inproc_cache_id] = (inproc_key, dict(result))
        return result

    key = _probe_key(engine_py, env_dir)
    cache_id = _norm_path_key(env_dir)
    if not force:
        with _PROBE_LOCK:
            cached = _PROBE_CACHE.get(cache_id)
            if cached is not None and cached[0] == key:
                return dict(cached[1])

    empty_payload: dict[str, Any] = {
        "modules": {m: False for m in _ENGINE_PROBE_MODULES},
        "torch": {
            "installed": False,
            "version": None,
            "cuda_version": None,
            "hip_version": None,
            "cuda_available": False,
            "device_capability": None,
        },
        "onnxruntime": {
            "providers": [],
            "has_cpu_dist": False,
            "has_gpu_dist": False,
            "has_dml_dist": False,
            "package_conflict": False,
            "active_backend": "cpu",
            "gpu_ready": False,
        },
        "ctranslate2_cuda_missing": [],
    }
    try:
        completed = subprocess.run(
            [engine_py, "-c", _SUBPROCESS_PROBE_CODE],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=engine_subprocess_env(data_dir=data_dir),
            timeout=15,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        if completed.returncode == 0 and completed.stdout.strip():
            parsed = json.loads(completed.stdout.strip().splitlines()[-1])
            if isinstance(parsed, dict):
                empty_payload = parsed
    except Exception:
        logger.debug("Isolated engine environment probe failed for %s", engine_py, exc_info=True)

    result = {
        **empty_payload,
        "isolated": True,
        "python_executable": engine_py,
        "env_dir": str(env_dir),
        "manifest": manifest,
        "abi_compatible": abi_compatible,
        "needs_upgrade": needs_upgrade,
    }
    with _PROBE_LOCK:
        _PROBE_CACHE[cache_id] = (key, dict(result))
    return result


def probe_torch_device_capability(*, force: bool = False, data_dir: Path | str | None = None) -> tuple[int | None, bool]:
    """Probe CUDA/ROCm compute capability via the engine interpreter without importing torch in parent."""
    env_dir = engine_env_dir(data_dir)
    engine_py = engine_python_executable(data_dir)
    key = _probe_key(engine_py, env_dir)
    cache_id = _norm_path_key(env_dir)
    if not force:
        with _PROBE_LOCK:
            cached = _TORCH_CAP_CACHE.get(cache_id)
            if cached is not None and cached[0] == key:
                return cached[1]

    probe_code = (
        "import json\n"
        "try:\n"
        " import torch\n"
        " if not torch.cuda.is_available():\n"
        "  print(json.dumps({'major': None, 'rocm': False}))\n"
        " else:\n"
        "  cap = int(torch.cuda.get_device_capability(0)[0])\n"
        "  rocm = bool(getattr(getattr(torch, 'version', None), 'hip', None))\n"
        "  print(json.dumps({'major': cap, 'rocm': rocm}))\n"
        "except Exception:\n"
        " print(json.dumps({'major': None, 'rocm': False}))\n"
    )
    result: tuple[int | None, bool] = (None, False)
    try:
        completed = subprocess.run(
            [engine_py, "-c", probe_code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=engine_subprocess_env(data_dir=data_dir),
            timeout=20,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        if completed.returncode == 0 and completed.stdout.strip():
            data = json.loads(completed.stdout.strip().splitlines()[-1])
            major = data.get("major")
            result = ((int(major) if major is not None else None), bool(data.get("rocm")))
    except Exception:
        pass
    with _PROBE_LOCK:
        _TORCH_CAP_CACHE[cache_id] = (key, result)
    return result


def engine_env_summary(
    *,
    data_dir: Path | str | None = None,
    force_probe: bool = False,
    active_diffsinger_backend: str = "",
) -> dict[str, Any]:
    """Return a structured summary for diagnostics and ``/api/system/engine-env``."""
    bundled = is_bundled_runtime()
    settings = get_engine_settings(data_dir)
    ext = external_dir(data_dir)
    env_dir = engine_env_dir(data_dir)
    cache_dir = engine_cache_dir(data_dir) if bundled else None
    probe = probe_engine_env(force=force_probe, data_dir=data_dir)
    manifest = probe.get("manifest")
    installed_profile = str((manifest or {}).get("profile") or "").strip().lower()
    installed = bool(
        (probe.get("isolated") and manifest is not None)
        or (probe.get("isolated") and bool(probe.get("torch", {}).get("installed")))
    )
    return {
        "mode": "bundled" if bundled else "source",
        "ai_root": settings["ai_root"],
        "default_ai_root": settings["default_ai_root"],
        "is_default_ai_root": settings["is_default_ai_root"],
        "previous_ai_root": settings["previous_ai_root"],
        "previous_ai_root_has_files": settings["previous_ai_root_has_files"],
        "has_installed_content": settings["has_installed_content"],
        "env_dir": str(env_dir),
        "external_dir": str(ext),
        "cache_dir": str(cache_dir) if cache_dir is not None else "",
        "python_executable": str(probe.get("python_executable") or sys.executable),
        "isolated": bool(probe.get("isolated")),
        "installed": installed,
        "installed_profile": installed_profile,
        "ready": bool(installed and probe.get("abi_compatible", True)),
        "abi_compatible": bool(probe.get("abi_compatible", True)),
        "needs_upgrade": bool(probe.get("needs_upgrade", False)),
        "manifest": manifest,
        "active_diffsinger_backend": active_diffsinger_backend,
    }
