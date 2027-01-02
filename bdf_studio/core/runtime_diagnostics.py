"""Runtime hardware, FFmpeg, and open-source model readiness diagnostics."""
from __future__ import annotations

import contextvars
import copy
import importlib.metadata
import importlib.util
import ipaddress
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from bdf_studio.core.diffsinger_library import DiffSingerLibrary, is_vocoder_compatible
from bdf_studio.core.engine_env import (
    ENV_AI_ROOT,
    ENV_EXTERNAL_DIR,
    engine_env_summary,
    is_bundled_runtime,
    is_isolated_engine_python,
    probe_engine_env,
)
from bdf_studio.core.engine_env import (
    external_dir as resolve_external_dir,
)
from bdf_studio.core.gpu_detection import (
    detect_windows_non_nvidia_gpu,
    query_linux_rocm_gpu,
)
from bdf_studio.core.platform_utils import (
    env_get,
    ffmpeg_install_hint,
    find_nvidia_smi,
    is_absolute_filesystem_path,
    is_windows,
    query_windows_memory_commit,
    subprocess_no_window_kwargs,
    utf8_subprocess_env,
    windows_msvc_install_hint,
)
from bdf_studio.engines.vram import query_cuda_visible_nvidia_gpu, vram_manager

_ROOT = Path(__file__).resolve().parents[2]
_DATA = Path(env_get("BDF_STUDIO_DATA_DIR", _ROOT / "data"))
_ACTIVE_DIAGNOSTICS_DATA_DIR: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "bdf_studio_active_diagnostics_data_dir",
    default=None,
)


def _has_nonempty_dir(path: Path) -> bool:
    try:
        return path.is_dir() and any(path.iterdir())
    except OSError:
        return False


def _inspect_torch_metadata(data_dir: Path | None = None) -> dict[str, Any]:
    """Inspect installed PyTorch metadata without importing torch or initializing CUDA/ROCm."""
    effective_data = data_dir if data_dir is not None else _ACTIVE_DIAGNOSTICS_DATA_DIR.get()
    if is_isolated_engine_python(effective_data):
        t_info = probe_engine_env(data_dir=effective_data).get("torch") or {}
        return {
            "torch_installed": bool(t_info.get("installed")),
            "torch_version": t_info.get("version"),
            "torch_cuda_version": t_info.get("cuda_version"),
            "torch_hip_version": t_info.get("hip_version"),
        }
    loaded = sys.modules.get("torch")
    if loaded is not None:
        version = getattr(loaded, "__version__", None)
        cuda_ver = getattr(getattr(loaded, "version", None), "cuda", None)
        hip_ver = getattr(getattr(loaded, "version", None), "hip", None)
        return {
            "torch_installed": True,
            "torch_version": str(version) if version else None,
            "torch_cuda_version": str(cuda_ver) if cuda_ver else None,
            "torch_hip_version": str(hip_ver) if hip_ver else None,
        }

    if importlib.util.find_spec("torch") is None:
        return {
            "torch_installed": False,
            "torch_version": None,
            "torch_cuda_version": None,
            "torch_hip_version": None,
        }

    try:
        version = importlib.metadata.version("torch")
    except importlib.metadata.PackageNotFoundError:
        version = None
    cuda_ver: str | None = None
    hip_ver: str | None = None
    # PyTorch wheels may strip the local +cuXY/+rocmX.Y tag from distribution metadata even
    # though torch/version.py inside the package retains both the full version and
    # CUDA/HIP runtime. Read that small metadata file directly; do not import torch or
    # initialize GPU contexts merely to render a diagnostics panel.
    spec = importlib.util.find_spec("torch")
    origin = getattr(spec, "origin", None)
    if origin:
        version_py = Path(origin).with_name("version.py")
        try:
            version_text = version_py.read_text(encoding="utf-8")
        except OSError:
            version_text = ""
        package_version = re.search(r"^__version__\s*=\s*['\"]([^'\"]+)", version_text, re.M)
        package_cuda = re.search(r"^cuda(?::[^=]+)?=\s*['\"]([^'\"]+)", version_text, re.M)
        package_hip = re.search(r"^hip(?::[^=]+)?=\s*['\"]([^'\"]+)", version_text, re.M)
        if package_version:
            version = package_version.group(1)
        if package_cuda:
            cuda_ver = package_cuda.group(1)
        if package_hip:
            hip_ver = package_hip.group(1)
    if version and not cuda_ver:
        match = re.search(r"\+cu(\d+)", version)
        if match:
            digits = match.group(1)
            cuda_ver = f"{digits[:-1]}.{digits[-1]}" if len(digits) >= 2 else digits
    if version and not hip_ver:
        match = re.search(r"\+rocm([\d.]+)", version, re.IGNORECASE)
        if match:
            hip_ver = match.group(1)
    return {
        "torch_installed": True,
        "torch_version": version,
        "torch_cuda_version": cuda_ver,
        "torch_hip_version": hip_ver,
    }


def _lightweight_vram_status() -> dict[str, Any]:
    """Read VRAM manager configuration/reservation without triggering torch/CUDA init."""
    if hasattr(vram_manager, "budget_gb"):
        lock = getattr(vram_manager, "_lock", None)
        if lock is not None:
            with lock:
                active_res = getattr(vram_manager, "_active", None)
                budget_gb = float(getattr(vram_manager, "budget_gb", 0.0))
        else:
            active_res = getattr(vram_manager, "_active", None)
            budget_gb = float(getattr(vram_manager, "budget_gb", 0.0))
        active = getattr(active_res, "engine", None) if active_res is not None else None
        return {"budget_gb": budget_gb, "active": active}
    return dict(vram_manager.status())


def _is_loopback_host_env() -> bool:
    raw = str(env_get("BDF_STUDIO_HOST", "127.0.0.1") or "127.0.0.1").strip().lower().strip("[]")
    if raw in {"127.0.0.1", "localhost", "::1"}:
        return True
    try:
        addr = ipaddress.ip_address(raw)
        if addr.is_loopback:
            return True
        mapped = getattr(addr, "ipv4_mapped", None)
        return bool(mapped is not None and mapped.is_loopback)
    except ValueError:
        return False


_WIN_PATH_STOP_WORDS = (
    r"failed|error|warning|not|is|was|were|at|in|on|for|with|from|to|by|and|or|"
    r"missing|denied|invalid|returned|exited|exists|found|cannot|could|did"
)
_EMBEDDED_WIN_SPACED_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/](?:Users|Program Files(?: \(x86\))?|Documents and Settings)[\\/]"
    r"(?:[^\s\\/;,\"'<>|*?\r\n\t]+(?:\s+(?!(?:" + _WIN_PATH_STOP_WORDS + r")\b)[^\s\\/;,\"'<>|*?\r\n\t]+)*)"
    r"(?:[\\/][^\s;),\"'<>|*?\r\n\t]+)*",
    re.IGNORECASE,
)
_EMBEDDED_WIN_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:(?![\\/]{2})[\\/](?:[^\\/;\r\n\"'<>|*?\t]+[\\/])*[^\s;),\"'<>|*?\r\n\t]+"
)
_EMBEDDED_POSIX_PATH_RE = re.compile(r"(?<![:/\w])/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]*")


def _redact_string_paths(value: str) -> str:
    if is_absolute_filesystem_path(value):
        return "[redacted]"
    cleaned = _EMBEDDED_WIN_SPACED_PATH_RE.sub("[redacted]", value)
    cleaned = _EMBEDDED_WIN_PATH_RE.sub("[redacted]", cleaned)
    cleaned = _EMBEDDED_POSIX_PATH_RE.sub("[redacted]", cleaned)
    return cleaned


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_string_paths(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    return value


def redact_runtime_diagnostics(payload: dict[str, Any]) -> dict[str, Any]:
    """Redact host filesystem paths from diagnostic payloads exposed to remote clients."""
    redacted = copy.deepcopy(payload)
    plat = redacted.get("platform")
    if isinstance(plat, dict) and plat.get("python_executable"):
        plat["python_executable"] = "[redacted]"
    gpu = redacted.get("gpu")
    if isinstance(gpu, dict) and gpu.get("nvidia_smi"):
        gpu["nvidia_smi"] = "[redacted]"
    ffmpeg = redacted.get("ffmpeg")
    if isinstance(ffmpeg, dict):
        if ffmpeg.get("ffmpeg_path"):
            ffmpeg["ffmpeg_path"] = "[redacted]"
        if ffmpeg.get("ffprobe_path"):
            ffmpeg["ffprobe_path"] = "[redacted]"
    vc = redacted.get("vc_redist")
    if isinstance(vc, dict) and vc.get("dll_path"):
        vc["dll_path"] = "[redacted]"
    models = redacted.get("models")
    if isinstance(models, list):
        for entry in models:
            if isinstance(entry, dict) and entry.get("path"):
                entry["path"] = "[redacted]"
    setup = redacted.get("setup_commands")
    if isinstance(setup, dict):
        for key, cmd in list(setup.items()):
            if isinstance(cmd, str):
                setup[key] = re.sub(
                    r'^"[^"]+"\s+(?=scripts/bootstrap_models\.py\b)',
                    "python ",
                    cmd,
                )
    eng_env = redacted.get("engine_env")
    if isinstance(eng_env, dict):
        for field in (
            "ai_root",
            "default_ai_root",
            "previous_ai_root",
            "env_dir",
            "external_dir",
            "cache_dir",
            "python_executable",
        ):
            if eng_env.get(field):
                eng_env[field] = "[redacted]"
    return _redact_value(redacted)


def _collect_gpu_status() -> dict[str, Any]:
    nvidia_smi = find_nvidia_smi()
    gpu = query_cuda_visible_nvidia_gpu()
    vram_status = _lightweight_vram_status()
    torch_info = _inspect_torch_metadata()
    win = is_windows()

    vendor: str | None = None
    backend = "cpu"
    name: str | None = None
    total_gb: float | None = None
    free_gb: float | None = None
    driver_version: str | None = None
    min_driver_version: str | None = None
    driver_ok: bool | None = True
    rocm_supported = False
    directml_supported = False
    compute_supported = False
    driver_download_url: str | None = None

    if gpu is not None:
        vendor = "nvidia"
        backend = "cuda"
        name = str(gpu["name"])
        total_gb = round(float(gpu["total_gb"]), 2)
        free_gb = round(float(gpu["free_gb"]), 2)
        directml_supported = win
        compute_supported = True
        if torch_info["torch_installed"] and torch_info["torch_cuda_version"]:
            status = "ok"
            detail = (
                f"{gpu['name']} ({gpu['free_gb']:.1f}/{gpu['total_gb']:.1f} GB free, "
                f"CUDA {torch_info['torch_cuda_version']})"
            )
        elif not torch_info["torch_installed"]:
            status = "warning"
            detail = f"{gpu['name']} detected, but PyTorch is not installed."
        else:
            status = "warning"
            detail = (
                f"{gpu['name']} detected, but PyTorch ({torch_info['torch_version'] or 'CPU'}) "
                "has no CUDA build."
            )
    elif nvidia_smi:
        vendor = "nvidia"
        status = "unavailable"
        detail = "NVIDIA driver found, but no CUDA-visible GPU is exposed."
    else:
        alt_gpu = detect_windows_non_nvidia_gpu() if win else query_linux_rocm_gpu()
        if alt_gpu is not None:
            vendor = str(alt_gpu.get("vendor") or "other")
            name = str(alt_gpu.get("name") or "") or None
            raw_total = alt_gpu.get("total_gb")
            raw_free = alt_gpu.get("free_gb")
            total_gb = round(float(raw_total), 2) if raw_total is not None else None
            free_gb = round(float(raw_free), 2) if raw_free is not None else None
            driver_version = alt_gpu.get("driver_version")
            min_driver_version = alt_gpu.get("min_driver_version")
            driver_ok = alt_gpu.get("driver_ok")
            rocm_supported = bool(alt_gpu.get("rocm_supported"))
            directml_supported = bool(alt_gpu.get("directml_supported"))
            compute_supported = bool(alt_gpu.get("compute_supported"))
            driver_download_url = alt_gpu.get("driver_download_url")

            if vendor == "amd" and rocm_supported:
                backend = "rocm"
                if driver_ok is False:
                    status = "warning"
                    detail = (
                        f"{name} detected, but AMD driver {driver_version} is below "
                        f"{min_driver_version}; update AMD Adrenalin before installing AI engines."
                    )
                elif torch_info["torch_installed"] and torch_info["torch_hip_version"]:
                    status = "ok"
                    mem_text = (
                        f"{free_gb:.1f}/{total_gb:.1f} GB free, "
                        if free_gb is not None and total_gb is not None
                        else ""
                    )
                    detail = f"{name} ({mem_text}ROCm {torch_info['torch_hip_version']})"
                elif not torch_info["torch_installed"]:
                    status = "warning"
                    detail = f"{name} detected, but PyTorch (ROCm) is not installed."
                else:
                    status = "warning"
                    detail = (
                        f"{name} detected, but PyTorch ({torch_info['torch_version'] or 'CPU'}) "
                        "has no ROCm build."
                    )
            else:
                backend = "directml" if directml_supported else "cpu"
                status = "warning"
                detail = (
                    f"{name} supports DiffSinger GPU acceleration; "
                    "SoulX-Singer and ACE-Step 1.5 are not supported on this GPU."
                )
        else:
            status = "unavailable"
            detail = "No supported GPU detected; CPU authoring and local preview work normally."

    return {
        "status": status,
        "vendor": vendor,
        "backend": backend,
        "nvidia_smi": nvidia_smi,
        "name": name,
        "total_gb": total_gb,
        "free_gb": free_gb,
        "vram_budget_gb": float(vram_status["budget_gb"]),
        "active_engine": vram_status["active"],
        "torch_installed": torch_info["torch_installed"],
        "torch_version": torch_info["torch_version"],
        "torch_cuda_version": torch_info["torch_cuda_version"],
        "torch_hip_version": torch_info["torch_hip_version"],
        "driver_version": driver_version,
        "min_driver_version": min_driver_version,
        "driver_ok": driver_ok,
        "rocm_supported": rocm_supported,
        "directml_supported": directml_supported,
        "compute_supported": compute_supported,
        "driver_download_url": driver_download_url,
        "detail": detail,
    }


def _collect_memory_status() -> dict[str, Any]:
    win = is_windows()
    if win:
        metrics = query_windows_memory_commit(force=True)
        if metrics is None:
            return {
                "status": "unknown",
                "is_windows": True,
                "physical_total_gb": None,
                "commit_limit_gb": None,
                "pagefile_headroom_gb": None,
                "detail": "Unable to query Windows memory commit limit.",
            }
        headroom = metrics["pagefile_headroom_gb"]
        status = "warning" if headroom < 8.0 else "ok"
        detail = (
            f"Physical RAM {metrics['physical_total_gb']:.1f} GB, "
            f"commit limit {metrics['commit_limit_gb']:.1f} GB "
            f"(pagefile headroom {headroom:.1f} GB)."
        )
        return {
            "status": status,
            "is_windows": True,
            "physical_total_gb": metrics["physical_total_gb"],
            "commit_limit_gb": metrics["commit_limit_gb"],
            "pagefile_headroom_gb": headroom,
            "detail": detail,
        }

    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            values_kb: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if ":" in line:
                    key, _, rest = line.partition(":")
                    parts = rest.strip().split()
                    if parts and parts[0].isdigit():
                        values_kb[key] = int(parts[0])
            if "MemTotal" in values_kb:
                total_gb = round(values_kb["MemTotal"] / (1024 * 1024), 2)
                avail_kb = values_kb.get("MemAvailable", values_kb.get("MemFree"))
                avail_str = (
                    f", {avail_kb / (1024 * 1024):.1f} GB available"
                    if avail_kb is not None
                    else ""
                )
                return {
                    "status": "ok",
                    "is_windows": False,
                    "physical_total_gb": total_gb,
                    "commit_limit_gb": None,
                    "pagefile_headroom_gb": None,
                    "detail": f"Physical RAM {total_gb:.1f} GB{avail_str}.",
                }
        except OSError:
            pass
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
                **subprocess_no_window_kwargs(),
            )
            raw_bytes = (proc.stdout or "").strip()
            if proc.returncode == 0 and raw_bytes.isdigit():
                total_gb = round(int(raw_bytes) / (1024 ** 3), 2)
                return {
                    "status": "ok",
                    "is_windows": False,
                    "physical_total_gb": total_gb,
                    "commit_limit_gb": None,
                    "pagefile_headroom_gb": None,
                    "detail": f"Physical RAM {total_gb:.1f} GB.",
                }
        except (OSError, subprocess.SubprocessError, ValueError):
            pass

    return {
        "status": "unknown",
        "is_windows": False,
        "physical_total_gb": None,
        "commit_limit_gb": None,
        "pagefile_headroom_gb": None,
        "detail": "Host RAM query unavailable.",
    }


def _collect_ffmpeg_status() -> dict[str, Any]:
    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    install_hint = ffmpeg_install_hint("librubberband & libass")
    if not ffmpeg_path or not ffprobe_path:
        missing = "ffmpeg" if not ffmpeg_path else "ffprobe"
        return {
            "status": "missing",
            "ffmpeg_path": ffmpeg_path,
            "ffprobe_path": ffprobe_path,
            "version": None,
            "has_rubberband": False,
            "has_subtitles": False,
            "install_hint": install_hint,
            "detail": f"Required {missing} executable was not found in PATH.",
        }

    version_line: str | None = None
    has_rubberband = False
    has_subtitles = False
    env = utf8_subprocess_env()
    try:
        ver_proc = subprocess.run(
            [ffmpeg_path, "-version"],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        if ver_proc.returncode == 0 and ver_proc.stdout.strip():
            version_line = ver_proc.stdout.splitlines()[0].strip()
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        filt_proc = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-filters"],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        filters_out = filt_proc.stdout or ""
        has_rubberband = bool(re.search(r"\brubberband\b", filters_out))
        has_subtitles = bool(re.search(r"\bsubtitles\b", filters_out))
    except (OSError, subprocess.SubprocessError):
        pass

    if has_rubberband and has_subtitles:
        status = "ok"
        detail = "FFmpeg & ffprobe ready (librubberband + libass subtitles enabled)."
    else:
        missing_filters = [
            name
            for name, ok in (("librubberband", has_rubberband), ("libass subtitles", has_subtitles))
            if not ok
        ]
        status = "warning"
        detail = f"FFmpeg found, but missing {', '.join(missing_filters)} filter support."

    return {
        "status": status,
        "ffmpeg_path": ffmpeg_path,
        "ffprobe_path": ffprobe_path,
        "version": version_line,
        "has_rubberband": has_rubberband,
        "has_subtitles": has_subtitles,
        "install_hint": install_hint,
        "detail": detail,
    }


def _collect_windows_vc_redist_status(
    *,
    win: bool | None = None,
    system_root: str | None = None,
) -> dict[str, Any]:
    """Check Microsoft Visual C++ 2015-2022 x64 Redistributable DLL presence on Windows."""
    on_windows = is_windows() if win is None else bool(win)
    if not on_windows:
        return {
            "status": "not_applicable",
            "dll_path": None,
            "detail": "MSVC C++ runtime check applies only to Windows hosts.",
            "install_hint": "",
        }
    root_dir = Path(system_root or os.environ.get("SystemRoot") or r"C:\Windows")
    sys32 = root_dir / "System32"
    vc140_1 = sys32 / "vcruntime140_1.dll"
    vc140 = sys32 / "vcruntime140.dll"
    if vc140_1.is_file() and vc140.is_file():
        return {
            "status": "ok",
            "dll_path": str(vc140_1),
            "detail": f"Microsoft Visual C++ 2015-2022 Redistributable present ({vc140_1}).",
            "install_hint": "",
        }
    hint = (
        "Install Microsoft Visual C++ 2015-2022 Redistributable (x64): "
        "https://aka.ms/vs/17/release/vc_redist.x64.exe "
        "(or `winget install Microsoft.VCRedist.2015+.x64`)"
    )
    missing = [str(p) for p in (vc140, vc140_1) if not p.is_file()]
    return {
        "status": "missing",
        "dll_path": str(vc140_1),
        "detail": (
            f"Missing Microsoft Visual C++ Redistributable runtime DLL(s): {', '.join(missing)}; "
            "ONNX Runtime CUDA/DirectML and PyTorch native extensions may fail to load."
        ),
        "install_hint": hint,
    }


def _missing_python_modules(modules: list[str], data_dir: Path | None = None) -> list[str]:
    """Return importable module names absent from the active engine Python environment."""
    effective_data = data_dir if data_dir is not None else _ACTIVE_DIAGNOSTICS_DATA_DIR.get()
    if is_isolated_engine_python(effective_data):
        env_modules = probe_engine_env(data_dir=effective_data).get("modules") or {}
        return [module for module in modules if not bool(env_modules.get(module))]
    missing: list[str] = []
    for module in modules:
        try:
            present = importlib.util.find_spec(module) is not None
        except (ImportError, AttributeError, ValueError):
            present = False
        if not present:
            missing.append(module)
    return missing


def _missing_faster_whisper_cuda_runtime(data_dir: Path | None = None) -> list[str]:
    """Return CUDA 12 runtime packages needed by ctranslate2 GPU transcription."""
    if sys.platform != "linux" or platform.machine().lower() not in {"x86_64", "amd64"}:
        return []
    effective_data = data_dir if data_dir is not None else _ACTIVE_DIAGNOSTICS_DATA_DIR.get()
    if is_isolated_engine_python(effective_data):
        return list(probe_engine_env(data_dir=effective_data).get("ctranslate2_cuda_missing") or [])
    return _missing_python_modules(["nvidia.cublas", "nvidia.cudnn"])


def _is_nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _display_model_path(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _collect_models_status(
    root: Path,
    data: Path,
    cuda_capable: bool = False,
    *,
    rocm_windows: bool = False,
) -> list[dict[str, Any]]:
    use_engine_external = bool(
        is_bundled_runtime()
        or str(env_get(ENV_EXTERNAL_DIR, "") or "").strip()
        or str(env_get(ENV_AI_ROOT, "") or "").strip()
    )
    external = resolve_external_dir(data) if use_engine_external else (root / "external")
    soulx_env = (env_get("BDF_STUDIO_SOULX_REPO", "") or "").strip()
    soulx_dir = Path(soulx_env).expanduser().resolve() if soulx_env else (external / "SoulX-Singer")
    soulx_ckpt = soulx_dir / "pretrained_models/SoulX-Singer"
    soulx_missing = [
        _display_model_path(p, root)
        for p in (
            soulx_dir / "cli/inference.py",
            soulx_ckpt / "model.pt",
            soulx_ckpt / "model-svc.pt",
        )
        if not _is_nonempty_file(p)
    ]
    soulx_status = "ready" if not soulx_missing else ("partial" if soulx_dir.exists() else "missing")
    soulx_dependency_missing = _missing_python_modules([
        "librosa",
        "beartype",
        "rotary_embedding_torch",
        "loralib",
        "ml_collections",
        "omegaconf",
        "transformers",
    ])
    if soulx_status == "ready" and soulx_dependency_missing:
        soulx_status = "partial"
    soulx_missing.extend(f"python module {module}" for module in soulx_dependency_missing)

    preprocess_dir = soulx_ckpt.parent / "SoulX-Singer-Preprocess"
    preprocess_ready = _has_nonempty_dir(preprocess_dir)
    preprocess_status = (
        "ready" if preprocess_ready else ("partial" if preprocess_dir.exists() else "missing")
    )
    preprocess_required_modules = [
        "ToJyutping",
        "g2pM",
        "g2p_en",
        "funasr",
        *([] if is_windows() else ["nemo"]),
        "pyworld",
        "parselmouth",
        "pretty_midi",
        "mido",
        "webrtcvad",
    ]
    preprocess_dependency_missing = _missing_python_modules(preprocess_required_modules)
    if is_windows() and _missing_python_modules(["nemo"]) and _missing_python_modules(["faster_whisper"]):
        preprocess_dependency_missing.append("nemo (or faster_whisper)")
    if preprocess_status == "ready" and preprocess_dependency_missing:
        preprocess_status = "partial"
    preprocess_missing = [] if preprocess_ready else [_display_model_path(preprocess_dir, root)]
    preprocess_missing.extend(f"python module {module}" for module in preprocess_dependency_missing)

    acestep_env = (env_get("BDF_STUDIO_ACESTEP_REPO", "") or "").strip()
    acestep_dir = Path(acestep_env).expanduser().resolve() if acestep_env else (external / "ACE-Step-1.5")
    acestep_ckpts = acestep_dir / "checkpoints"
    acestep_missing: list[str] = []
    for req_file in (acestep_dir / "cli.py", acestep_dir / "acestep/inference.py"):
        if not _is_nonempty_file(req_file):
            acestep_missing.append(_display_model_path(req_file, root))
    for req_dir in (acestep_ckpts / "acestep-v15-turbo", acestep_ckpts / "acestep-v15-base"):
        if not _has_nonempty_dir(req_dir):
            acestep_missing.append(_display_model_path(req_dir, root))
    acestep_status = (
        "ready" if not acestep_missing else ("partial" if acestep_dir.exists() else "missing")
    )
    # BDF Studio launches ACE-Step with the PyTorch LM backend, so nano-vllm,
    # FlashAttention and training-only packages are intentionally not readiness
    # requirements here. On Windows ROCm, torchao and torchcodec are incompatible
    # with AMD ROCm PyTorch wheels and are excluded intentionally.
    acestep_required_modules = [
        "toml",
        "transformers",
        "diffusers",
        "loguru",
        "accelerate",
        "diskcache",
        "vector_quantize_pytorch",
        *([] if rocm_windows else ["torchao", "torchcodec"]),
        "typer",
        "pytorch_wavelets",
        "pywt",
        "safetensors",
    ]
    acestep_dependency_missing = _missing_python_modules(acestep_required_modules)
    if acestep_status == "ready" and acestep_dependency_missing:
        acestep_status = "partial"
    acestep_missing.extend(f"python module {module}" for module in acestep_dependency_missing)

    piper_available = importlib.util.find_spec("piper_tts") is not None
    piper_zh_missing = _missing_python_modules(["unicode_rbnf", "sentence_stream", "transformers", "g2pw"])
    voices_dir = data / "speech_voices"
    installed_voices = (
        sorted(p.stem for p in voices_dir.glob("*.onnx") if p.is_file())
        if voices_dir.is_dir()
        else []
    )
    if piper_available:
        piper_detail = (
            f"piper-tts installed; {len(installed_voices)} cached voice(s)"
            if installed_voices
            else "piper-tts installed; voices download on first Speech synthesis."
        )
        if piper_zh_missing:
            piper_detail += f" Chinese voices need optional deps: {', '.join(piper_zh_missing)}."
    else:
        piper_detail = "piper-tts package is missing from the Python environment."

    demucs_available = not _missing_python_modules(["demucs"])
    faster_whisper_available = not _missing_python_modules(["faster_whisper"])
    faster_whisper_missing = [] if faster_whisper_available else ["faster_whisper"]
    faster_whisper_cuda_missing = (
        _missing_faster_whisper_cuda_runtime() if faster_whisper_available and cuda_capable else []
    )
    faster_whisper_missing.extend(f"CUDA runtime module {module}" for module in faster_whisper_cuda_missing)
    if not faster_whisper_available:
        faster_whisper_status = "missing"
        faster_whisper_detail = "Optional lyric transcription backend; install with `pip install -e .[audio]`."
    elif faster_whisper_cuda_missing:
        faster_whisper_status = "partial"
        faster_whisper_detail = (
            "faster-whisper is installed, but ctranslate2 cannot use the detected CUDA GPU until "
            "the CUDA 12 cuBLAS/cuDNN Python runtime packages are installed; reinstall with `pip install -e .[gpu]`."
        )
    else:
        faster_whisper_status = "ready"
        faster_whisper_detail = (
            "faster-whisper package installed; transcription weights download/cache on first use."
        )

    from bdf_studio.engines.fluidsynth import fluidsynth_status

    fluidsynth = fluidsynth_status()
    if fluidsynth["available"]:
        fluidsynth_state = "ready"
    elif fluidsynth["library_installed"] or fluidsynth["executable"]:
        fluidsynth_state = "partial"
    else:
        fluidsynth_state = "missing"
    fluidsynth_missing = []
    if not fluidsynth["library_installed"]:
        fluidsynth_missing.append("fluidsynth shared library")
    if not fluidsynth["soundfont_path"]:
        fluidsynth_missing.append("GM SF2 SoundFont")

    return [
        {
            "id": "soulx_singer",
            "name": "SoulX-Singer (SVS & SVC)",
            "status": soulx_status,
            "path": str(soulx_dir),
            "missing": soulx_missing,
            "detail": (
                "Source, SVS/SVC checkpoints and Python dependencies present."
                if soulx_status == "ready"
                else "Run scripts/bootstrap_models.py --install-deps to install SoulX-Singer weights and dependencies."
            ),
        },
        {
            "id": "soulx_preprocess",
            "name": "SoulX Reference Preprocess",
            "status": preprocess_status,
            "path": str(preprocess_dir),
            "missing": preprocess_missing,
            "detail": (
                "Reference voice preprocessing weights and Python dependencies ready."
                if preprocess_status == "ready"
                else "Missing SoulX-Singer-Preprocess checkpoints or Python dependencies."
            ),
        },
        {
            "id": "acestep_15",
            "name": "ACE-Step 1.5 (BGM / Stem / Cover)",
            "status": acestep_status,
            "path": str(acestep_dir),
            "missing": acestep_missing,
            "detail": (
                "Turbo & Base checkpoints and Python inference dependencies ready."
                if acestep_status == "ready"
                else "Run scripts/bootstrap_models.py --install-deps to install ACE-Step 1.5 weights and dependencies."
            ),
        },
        {
            "id": "piper_tts",
            "name": "Piper Neural Speech",
            "status": "ready" if piper_available else "missing",
            "path": str(voices_dir),
            "installed_voices": installed_voices,
            "zh_ready": piper_available and not piper_zh_missing,
            "zh_missing": piper_zh_missing,
            "missing": [] if piper_available else ["piper_tts"],
            "detail": piper_detail,
        },
        {
            "id": "fluidsynth_gm",
            "name": "FluidSynth General MIDI",
            "status": fluidsynth_state,
            "path": str(fluidsynth["soundfont_path"] or fluidsynth["executable"] or ""),
            "missing": fluidsynth_missing,
            "detail": str(fluidsynth["detail"]),
        },
        {
            "id": "demucs",
            "name": "Demucs Stem Separation",
            "status": "ready" if demucs_available else "missing",
            "path": "",
            "missing": [] if demucs_available else ["demucs"],
            "detail": (
                "demucs package installed."
                if demucs_available
                else "Optional stem separation backend; install with `pip install -e .[gpu]`."
            ),
        },
        {
            "id": "faster_whisper",
            "name": "faster-whisper Lyric Transcription",
            "status": faster_whisper_status,
            "path": "",
            "missing": faster_whisper_missing,
            "detail": faster_whisper_detail,
        },
    ]


def _inspect_ort_providers_lightweight() -> dict[str, Any]:
    """Check installed ONNX Runtime providers and package collisions without importing torch."""
    def _has_dist(name: str) -> bool:
        try:
            importlib.metadata.version(name)
            return True
        except Exception:
            return False

    has_cpu_dist = _has_dist("onnxruntime")
    has_gpu_dist = _has_dist("onnxruntime-gpu")
    has_dml_dist = _has_dist("onnxruntime-directml")
    providers: list[str] = []
    if importlib.util.find_spec("onnxruntime") is not None:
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
    dist_count = int(has_cpu_dist) + int(has_gpu_dist) + int(has_dml_dist)
    return {
        "providers": providers,
        "has_cpu_dist": has_cpu_dist,
        "has_gpu_dist": has_gpu_dist,
        "has_dml_dist": has_dml_dist,
        "package_conflict": dist_count > 1,
        "active_backend": active_backend,
        "gpu_ready": any(
            p in {"CUDAExecutionProvider", "DmlExecutionProvider", "TensorrtExecutionProvider", "ROCMExecutionProvider"}
            for p in providers
        ),
    }


def _collect_diffsinger_status(
    data: Path,
    *,
    cuda_capable: bool = False,
    directml_capable: bool = False,
) -> dict[str, Any]:
    ort_info = _inspect_ort_providers_lightweight()
    if is_isolated_engine_python(data):
        env_ort = probe_engine_env(data_dir=data).get("onnxruntime") or {}
        env_providers = set(env_ort.get("providers") or [])
        if not env_ort.get("package_conflict") and (
            "CUDAExecutionProvider" in env_providers or "ROCMExecutionProvider" in env_providers
        ):
            ort_info = env_ort
    ort_warning = ""
    if cuda_capable and "CUDAExecutionProvider" not in ort_info["providers"]:
        if ort_info["package_conflict"]:
            ort_warning = (
                "NVIDIA CUDA GPU detected, but CPU onnxruntime is co-installed with onnxruntime-gpu "
                "and shadowed CUDAExecutionProvider (DiffSinger will fall back to CPU). "
                "Run `python scripts/bootstrap_models.py --ensure-ort-gpu`."
            )
        elif ort_info["providers"] and not ort_info["gpu_ready"]:
            ort_warning = (
                "NVIDIA CUDA GPU detected, but onnxruntime exposes only CPUExecutionProvider "
                "(DiffSinger will run on CPU). Run `python scripts/bootstrap_models.py --ensure-ort-gpu`."
            )
    elif directml_capable and not ort_info["gpu_ready"] and ort_info["providers"]:
        if ort_info["package_conflict"]:
            ort_warning = (
                "GPU detected, but CPU onnxruntime shadowed onnxruntime-directml "
                "(DiffSinger will run on CPU). Run `python scripts/bootstrap_models.py --ensure-ort-dml`."
            )
        else:
            ort_warning = (
                "GPU detected, but onnxruntime exposes only CPUExecutionProvider "
                "(DiffSinger will run on CPU). Run `python scripts/bootstrap_models.py --ensure-ort-dml`."
            )
    try:
        lib = DiffSingerLibrary(data_dir=data)
        vbs = lib.list_voicebanks()
        vocs = lib.list_vocoders()
        ready = any(
            vb.ready and any(is_vocoder_compatible(vb, voc)[0] for voc in vocs)
            for vb in vbs
        )
        return {
            "ready": ready,
            "voicebanks_count": len(vbs),
            "vocoders_count": len(vocs),
            "onnxruntime_providers": ort_info["providers"],
            "onnxruntime_gpu_ready": ort_info["gpu_ready"],
            "onnxruntime_package_conflict": ort_info["package_conflict"],
            "active_backend": ort_info.get("active_backend", "cpu"),
            "warning": ort_warning,
            "voicebanks": [
                {"id": vb.id, "name": vb.name, "languages": list(vb.languages), "ready": vb.ready}
                for vb in vbs
            ],
            "vocoders": [
                {"id": voc.id, "name": voc.name, "source": voc.source, "ready": voc.ready}
                for voc in vocs
            ],
        }
    except Exception as exc:
        return {
            "ready": False,
            "voicebanks_count": 0,
            "vocoders_count": 0,
            "onnxruntime_providers": ort_info["providers"],
            "onnxruntime_gpu_ready": ort_info["gpu_ready"],
            "onnxruntime_package_conflict": ort_info["package_conflict"],
            "active_backend": ort_info.get("active_backend", "cpu"),
            "warning": ort_warning,
            "voicebanks": [],
            "vocoders": [],
            "error": str(exc),
        }


def collect_runtime_diagnostics(
    repo_root: Path | None = None,
    data_dir: Path | None = None,
    *,
    remote_mode: bool | None = None,
) -> dict[str, Any]:
    """Collect host, GPU, FFmpeg, memory, and model readiness diagnostics safely."""
    root = Path(repo_root) if repo_root is not None else _ROOT
    data = Path(data_dir) if data_dir is not None else _DATA

    token = _ACTIVE_DIAGNOSTICS_DATA_DIR.set(data)
    try:
        return _collect_runtime_diagnostics_impl(root, data, remote_mode=remote_mode)
    finally:
        _ACTIVE_DIAGNOSTICS_DATA_DIR.reset(token)


def _collect_runtime_diagnostics_impl(
    root: Path,
    data: Path,
    *,
    remote_mode: bool | None = None,
) -> dict[str, Any]:

    gpu = _collect_gpu_status()
    memory = _collect_memory_status()
    ffmpeg = _collect_ffmpeg_status()
    vc_redist = _collect_windows_vc_redist_status()
    win = is_windows()
    nvidia_capable = bool(gpu.get("vendor") == "nvidia" and gpu.get("name"))
    rocm_windows = bool(win and gpu.get("vendor") == "amd" and gpu.get("torch_hip_version"))
    models = _collect_models_status(
        root,
        data,
        cuda_capable=nvidia_capable,
        rocm_windows=rocm_windows,
    )
    fixture_mode = env_get("BDF_STUDIO_CI_SYNTH_FIXTURE") == "1"

    py_exe = sys.executable or "python"
    setup_commands = {
        "official": f'"{py_exe}" scripts/bootstrap_models.py --install-deps',
        "china_mirror": (
            f'"{py_exe}" scripts/bootstrap_models.py --install-deps '
            "--hf-endpoint https://hf-mirror.com "
            "--pypi-mirror https://pypi.tuna.tsinghua.edu.cn/simple"
        ),
        "vocal_official": f'"{py_exe}" scripts/bootstrap_models.py --vocal-only --install-deps',
        "vocal_china_mirror": (
            f'"{py_exe}" scripts/bootstrap_models.py --vocal-only --install-deps '
            "--hf-endpoint https://hf-mirror.com "
            "--pypi-mirror https://pypi.tuna.tsinghua.edu.cn/simple"
        ),
        "ffmpeg_install": (
            "winget install Gyan.FFmpeg" if win else "sudo apt-get install -y ffmpeg fonts-noto-cjk"
        ),
        "fluidsynth_install": (
            "Install FluidSynth plus a freely redistributable GM SF2 and set BDF_STUDIO_FLUIDSYNTH_SF2 to the .sf2 path"
            if win else "sudo apt-get install -y fluidsynth fluid-soundfont-gm"
        ),
        "windows_msvc": windows_msvc_install_hint() if win else "",
    }

    warnings: list[str] = []
    if ffmpeg["status"] != "ok":
        warnings.append(str(ffmpeg["detail"]))
    if memory["status"] == "warning":
        warnings.append(
            f"Windows pagefile headroom is {memory['pagefile_headroom_gb']:.1f} GB (< 8 GB); "
            "enable a system-managed pagefile to prevent os error 1455 / GPU commit OOM."
        )
    if gpu["status"] == "warning" and (gpu.get("compute_supported") or gpu.get("driver_ok") is False):
        warnings.append(str(gpu["detail"]))
    if vc_redist["status"] == "missing":
        warnings.append(str(vc_redist["detail"]))
    missing_core = [m["name"] for m in models[:3] if m["status"] != "ready"]
    if missing_core and (gpu.get("compute_supported") or gpu.get("vendor") is None):
        warnings.append(
            f"Model checkpoints not ready for: {', '.join(missing_core)}. "
            "Local authoring works, but real neural synthesis requires running bootstrap_models.py."
        )
    if fixture_mode:
        warnings.append("BDF_STUDIO_CI_SYNTH_FIXTURE=1 is active (deterministic test fixtures enabled).")

    cache_dir_status: dict[str, Any] = {"configured": False, "status": "ok", "error": None}
    raw_cache_dir = (env_get("BDF_STUDIO_CACHE_DIR", "") or "").strip()
    if raw_cache_dir:
        cache_dir_status["configured"] = True
        cache_path = Path(raw_cache_dir).expanduser()
        if cache_path.exists() and not cache_path.is_dir():
            cache_dir_status["status"] = "error"
            cache_dir_status["error"] = "BDF_STUDIO_CACHE_DIR points to a non-directory file; cache writes will fail"
            warnings.append(cache_dir_status["error"])

    model_by_id = {m["id"]: m for m in models}
    if ffmpeg["status"] == "missing":
        overall_status = "missing_required"
    elif (
        ffmpeg["status"] == "ok"
        and vc_redist["status"] != "missing"
        and cache_dir_status["status"] == "ok"
        and model_by_id["soulx_singer"]["status"] == "ready"
        and model_by_id["soulx_preprocess"]["status"] == "ready"
        and model_by_id["acestep_15"]["status"] == "ready"
        and memory["status"] != "warning"
        and gpu["status"] != "warning"
    ):
        overall_status = "ready"
    else:
        overall_status = "degraded"

    diffsinger_status = _collect_diffsinger_status(
        data,
        cuda_capable=nvidia_capable,
        directml_capable=bool(win and gpu.get("directml_supported") and not nvidia_capable),
    )
    if diffsinger_status.get("warning"):
        warnings.append(str(diffsinger_status["warning"]))
    engine_env_info = engine_env_summary(
        data_dir=data,
        active_diffsinger_backend=str(diffsinger_status.get("active_backend") or ""),
    )

    result = {
        "overall_status": overall_status,
        "fixture_mode": fixture_mode,
        "platform": {
            "os": "windows" if win else sys.platform,
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python_version": platform.python_version(),
            "python_executable": py_exe,
        },
        "engine_env": engine_env_info,
        "gpu": gpu,
        "memory": memory,
        "ffmpeg": ffmpeg,
        "vc_redist": vc_redist,
        "cache_dir": cache_dir_status,
        "models": models,
        "diffsinger": diffsinger_status,
        "setup_commands": setup_commands,
        "warnings": warnings,
    }
    is_remote = (not _is_loopback_host_env()) if remote_mode is None else bool(remote_mode)
    if is_remote:
        return redact_runtime_diagnostics(result)
    return result
