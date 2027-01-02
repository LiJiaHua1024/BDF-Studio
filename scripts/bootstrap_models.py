#!/usr/bin/env python3
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bdf_studio.core.gpu_detection import (  # noqa: E402
    AMD_WINDOWS_MIN_DRIVER,
    AMD_WINDOWS_ROCM_VERSION,
    detect_primary_gpu,
)
from bdf_studio.core.platform_utils import (  # noqa: E402
    ffmpeg_install_hint,
    find_git,
    find_nvidia_smi,
    is_windows,
    query_windows_memory_commit,
    subprocess_no_window_kwargs,
    utf8_subprocess_env,
    windows_msvc_install_hint,
)
from bdf_studio.engines.downloader import (  # noqa: E402
    download_hf,
    ensure_acestep_source,
    ensure_soulx_source,
    sync_acestep_model_code,
)

# Patch application and checkout only touch the local clone, so a stall means git itself is stuck.
_GIT_LOCAL_TIMEOUT_S = 120.0


def run(cmd, cwd=None, env=None, timeout=None):
    print("+", " ".join(map(str, cmd)))
    subprocess.run([str(x) for x in cmd], cwd=cwd, env=utf8_subprocess_env(env), check=True, timeout=timeout, **subprocess_no_window_kwargs())


def _probe_torch_cuda_subprocess() -> dict[str, object]:
    """Inspect PyTorch / CUDA / ROCm availability in an isolated subprocess so DLLs stay unlocked."""
    if "torch" in sys.modules:
        stub = sys.modules.get("torch")
        if stub is None:
            return {"installed": False, "cuda": False, "hip": None, "capability": None}
        if getattr(stub, "__file__", None) is None:
            try:
                avail = bool(stub.cuda.is_available())
                cap_fn = getattr(stub.cuda, "get_device_capability", None)
                cap = list(cap_fn(0)) if avail and callable(cap_fn) else None
                hip = getattr(getattr(stub, "version", None), "hip", None)
                return {"installed": True, "cuda": avail, "hip": str(hip) if hip else None, "capability": cap}
            except Exception:
                return {"installed": False, "cuda": False, "hip": None, "capability": None}
    probe = (
        "import json\n"
        "try:\n"
        " import torch\n"
        " avail = bool(torch.cuda.is_available())\n"
        " cap = list(torch.cuda.get_device_capability(0)) if avail else None\n"
        " hip = getattr(getattr(torch, 'version', None), 'hip', None)\n"
        " print(json.dumps({'installed': True, 'cuda': avail, 'hip': str(hip) if hip else None, 'capability': cap}))\n"
        "except Exception:\n"
        " print(json.dumps({'installed': False, 'cuda': False, 'hip': None, 'capability': None}))\n"
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=utf8_subprocess_env(),
            timeout=20,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        if completed.returncode == 0 and completed.stdout.strip():
            return json.loads(completed.stdout.strip().splitlines()[-1])
    except Exception:
        pass
    return {"installed": False, "cuda": False, "hip": None, "capability": None}


def _cuda_compute_capability() -> tuple[int, int] | None:
    cap = _probe_torch_cuda_subprocess().get("capability")
    if isinstance(cap, (list, tuple)) and len(cap) >= 2:
        return (int(cap[0]), int(cap[1]))
    return None


_REQ_LINE_RE = re.compile(
    r"^(?P<pkg>[A-Za-z0-9_.-]+)(?P<spec>[^;#]*?)(?P<marker>\s*;[^#]*)?(?P<comment>\s*#.*)?$"
)


def _installed_numpy_major() -> int | None:
    try:
        version = importlib.metadata.version("numpy")
        return int(version.split(".", 1)[0])
    except Exception:
        return None


def _rewrite_windows_prebuilt_wheels(lines: list[str]) -> tuple[list[str], list[str]]:
    """Prefer Windows prebuilt binary forks/relaxed pins to avoid MSVC builds & NumPy 1.x downgrades."""
    rewritten: list[str] = []
    notes: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("-"):
            rewritten.append(line)
            continue
        match = _REQ_LINE_RE.match(stripped)
        if not match:
            rewritten.append(line)
            continue
        pkg = match.group("pkg")
        spec = match.group("spec") or ""
        marker = match.group("marker") or ""
        comment = match.group("comment") or ""
        pkg_norm = pkg.lower().replace("_", "-")
        if pkg_norm == "webrtcvad":
            rewritten.append(f"webrtcvad-wheels{marker}{comment}")
            notes.append("webrtcvad -> webrtcvad-wheels")
        elif pkg_norm == "pyworld":
            rewritten.append(f"pyworld-prebuilt{marker}{comment}")
            notes.append("pyworld -> pyworld-prebuilt")
        elif pkg_norm == "editdistance" and "==" in spec:
            rewritten.append(f"editdistance{marker}{comment}")
            notes.append("editdistance pin relaxed for prebuilt Windows wheel")
        elif pkg_norm == "numpy" and "<2" in spec.replace(" ", ""):
            rewritten.append(f"numpy>=2.0,<2.6{marker}{comment}")
            notes.append("numpy<2 -> numpy>=2.0,<2.6 (preserve NumPy 2.x ABI on Windows)")
        elif pkg_norm in {"scipy", "numba", "soundfile", "matplotlib"} and spec.strip().startswith("=="):
            relaxed_spec = spec.replace("==", ">=", 1)
            rewritten.append(f"{pkg}{relaxed_spec}{marker}{comment}")
            notes.append(f"{pkg_norm} pin relaxed ({spec.strip()} -> {relaxed_spec.strip()}) to keep NumPy 2.x wheels intact")
        else:
            rewritten.append(line)
    return rewritten, notes


def _is_torch_pin(line: str) -> bool:
    stripped = line.strip()
    return any(
        stripped.startswith(f"{pkg}==") or stripped.startswith(f"{pkg} ==")
        # torchvision stays upstream-pinned; torch/torchaudio/torchcodec are centrally managed
        for pkg in ("torch", "torchaudio", "torchcodec")
    )


def _requirements_for_local_hardware(requirements: Path, *, rocm_windows: bool = False) -> Path:
    """Drop optional FlashAttention on Windows or pre-Ampere GPUs and relax py3.13/Windows/ROCm pins."""
    capability = _cuda_compute_capability()
    installed_numpy_major = _installed_numpy_major()
    drop_flash_attn = is_windows() or rocm_windows or capability is None or capability[0] < 8
    lines = requirements.read_text(encoding="utf-8").splitlines()
    if drop_flash_attn:
        filtered = [line for line in lines if not line.strip().startswith("flash-attn")]
        dropped_flash_attn = len(filtered) != len(lines)
    else:
        filtered = list(lines)
        dropped_flash_attn = False

    if rocm_windows:
        # AMD ROCm Windows PyTorch wheels centrally provide torch/torchaudio/torchvision;
        # torchao and torchcodec are incompatible with ROCm 7.2.1 Windows builds.
        rocm_excluded = {"torch", "torchaudio", "torchvision", "torchao", "torchcodec"}
        kept: list[str] = []
        for line in filtered:
            stripped = line.strip()
            match = _REQ_LINE_RE.match(stripped)
            if match and match.group("pkg").lower().replace("_", "-") in rocm_excluded:
                continue
            kept.append(line)
        filtered = kept

    # torch 1.x/2.2-era Linux wheels are compiled against the NumPy 1.x ABI. BDF Studio
    # provisions a current CUDA torch through its own [gpu] extra before installing
    # upstream requirements; downgrading it underneath a NumPy 2.x environment makes
    # every tensor/NumPy roundtrip emit _ARRAY_API errors and can leave cu12/cu13
    # runtime libraries shadowing one another. Keep the centrally provisioned torch
    # whenever NumPy 2 is present, just as Windows already does.
    drop_torch_pins = is_windows() or (installed_numpy_major or 0) >= 2
    if drop_torch_pins:
        rewritten_torch_lines: list[str] = []
        changed_torch_pins = False
        for line in filtered:
            stripped = line.strip()
            match = _REQ_LINE_RE.match(stripped)
            if match and _is_torch_pin(stripped):
                pkg = match.group("pkg")
                marker = match.group("marker") or ""
                comment = match.group("comment") or ""
                changed_torch_pins = True
                if pkg.lower().replace("_", "-") == "torchcodec":
                    # TorchCodec must track the centrally provisioned torch ABI; keeping the
                    # unversioned requirement lets pip select the compatible current wheel
                    # instead of upstream's torch-2.2-era exact pin.
                    rewritten_torch_lines.append(f"{pkg}{marker}{comment}")
                continue
            rewritten_torch_lines.append(line)
        filtered = rewritten_torch_lines
        if changed_torch_pins:
            reason = "on Windows" if is_windows() else "because NumPy 2.x is installed"
            print(f"Relaxing upstream torch pins {reason}; CUDA torch is provisioned centrally")

    if is_windows():
        filtered, wheel_notes = _rewrite_windows_prebuilt_wheels(filtered)
        for note in wheel_notes:
            print(f"Windows prebuilt wheel adjustment: {note}")
    if sys.version_info >= (3, 13):
        # numpy 1.x never published cp313 wheels on any platform; upstream numpy<2 pins
        # are unbuildable without a compiler and must relax to numpy 2.x (<2.6).
        relaxed = []
        for line in filtered:
            stripped = line.strip()
            match = _REQ_LINE_RE.match(stripped)
            if match and match.group("pkg").lower() == "numpy" and "<2" in (match.group("spec") or "").replace(" ", ""):
                marker = match.group("marker") or ""
                comment = match.group("comment") or ""
                relaxed.append(f"numpy>=2.0,<2.6{marker}{comment}")
                print("Relaxing numpy<2 pin on Python 3.13+ to numpy>=2.0,<2.6 (numpy 1.x has no cp313 wheels)")
            elif stripped.startswith("transformers=="):
                relaxed.append("transformers")
                print("Relaxing transformers pin on Python 3.13+ (pinned tokenizers chain has no cp313 wheels)")
            else:
                relaxed.append(line)
        filtered = relaxed
    elif not is_windows() and (_installed_numpy_major() or 0) >= 2:
        relaxed = []
        for line in filtered:
            match = _REQ_LINE_RE.match(line.strip())
            if match and match.group("pkg").lower() == "numpy" and "<2" in (match.group("spec") or "").replace(" ", ""):
                marker = match.group("marker") or ""
                comment = match.group("comment") or ""
                relaxed.append(f"numpy>=2.0,<2.6{marker}{comment}")
                print("Relaxing numpy<2 pin to preserve installed NumPy 2.x ABI")
            else:
                relaxed.append(line)
        filtered = relaxed
    if filtered == lines:
        return requirements
    with tempfile.NamedTemporaryFile(
        mode="w",
        prefix=f"{requirements.stem}.",
        suffix=".txt",
        encoding="utf-8",
        delete=False,
    ) as handle:
        handle.write("\n".join(filtered) + "\n")
        target = Path(handle.name)
    if dropped_flash_attn:
        if is_windows():
            print("Skipping optional flash-attn on Windows; ACE-Step uses SDPA/eager there")
        else:
            print(f"Skipping optional flash-attn on CUDA capability {capability or 'unavailable'}; ACE-Step uses SDPA/eager there")
    return target


def _windows_msvc_env() -> dict[str, str] | None:
    """Return an environment with the MSVC x64 toolchain initialized, or None.

    Several engine dependencies (editdistance, pyworld, webrtcvad) must compile
    C/C++ extensions on Windows; setuptools cannot always discover Build Tools
    on server SKUs, so initialize vcvarsall explicitly and use DISTUTILS_USE_SDK.
    """
    if not is_windows():
        return None
    pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    candidates = [
        base / f"Microsoft Visual Studio/2022/{edition}/VC/Auxiliary/Build/vcvarsall.bat"
        for base in (pf86, pf)
        for edition in ("BuildTools", "Community", "Professional", "Enterprise")
    ]
    vcvarsall = next((c for c in candidates if c.is_file()), None)
    if vcvarsall is None:
        return None
    comspec = os.environ.get("ComSpec") or shutil.which("cmd") or r"C:\Windows\System32\cmd.exe"
    try:
        proc = subprocess.run(
            f'"{comspec}" /u /c ""{vcvarsall}" x64 >nul 2>&1 && set"',
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    env = {}
    for line in proc.stdout.decode("utf-16le", errors="replace").splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            env[key] = value
    env["DISTUTILS_USE_SDK"] = "1"
    return env


def _pip_mirror_args(mirror: str) -> list[str]:
    return ["-i", mirror] if mirror else []


def _python_has_pip() -> bool:
    try:
        return importlib.util.find_spec("pip") is not None
    except (ImportError, AttributeError, ValueError):
        return False


def _find_uv() -> str | None:
    return shutil.which("uv")


def build_pip_command(action: str, *args: str) -> list[str]:
    """Build an install/uninstall command for the current interpreter, falling back to `uv pip`."""
    if action not in {"install", "uninstall"}:
        raise ValueError(f"unsupported pip action: {action}")
    if _python_has_pip():
        cmd = [sys.executable, "-m", "pip", action]
        if action == "uninstall":
            cmd.append("-y")
        cmd.extend(args)
        return cmd
    uv = _find_uv()
    if uv:
        return [uv, "pip", action, "--python", sys.executable, *args]
    raise RuntimeError(
        "Neither pip nor uv is available to install Python packages into this interpreter. "
        "Install pip (python -m ensurepip --upgrade) or uv (https://docs.astral.sh/uv/), then retry."
    )


def pip_uninstall_packages(packages: list[str]) -> None:
    if not packages:
        return
    run(build_pip_command("uninstall", *packages))


def pip_install_packages(packages: list[str], mirror: str = "") -> None:
    cmd = build_pip_command("install", *packages, *_pip_mirror_args(mirror))
    msvc_env = _windows_msvc_env()
    try:
        run(cmd, env=msvc_env)
    except subprocess.CalledProcessError:
        if is_windows() and msvc_env is None:
            print(
                "Windows C/C++ build failed and MSVC Build Tools were not detected. "
                f"Install them and retry: {windows_msvc_install_hint()}"
            )
        raise


def pip_install(requirements: Path, mirror: str = "", *, rocm_windows: bool = False) -> None:
    resolved = _requirements_for_local_hardware(requirements, rocm_windows=rocm_windows)
    try:
        pip_install_packages(["-r", str(resolved)], mirror)
    finally:
        if resolved != requirements:
            resolved.unlink(missing_ok=True)


# Pinned to the torch build ACE-Step pins for win32; bleeding-edge torch has shipped
# broken Windows CUDA wheels before. Env vars allow emergency overrides.
WINDOWS_TORCH_PIN = os.environ.get("BDF_STUDIO_WINDOWS_TORCH_PIN", os.environ.get("BDF_STUDIO_WINDOWS_TORCH_PIN", "torch==2.7.1+cu128"))
WINDOWS_TORCHAUDIO_PIN = os.environ.get("BDF_STUDIO_WINDOWS_TORCHAUDIO_PIN", os.environ.get("BDF_STUDIO_WINDOWS_TORCHAUDIO_PIN", "torchaudio==2.7.1+cu128"))

# Official AMD ROCm 7.2.1 PyTorch 2.9.1 wheels for Windows 11 (Python 3.12).
AMD_WINDOWS_ROCM_BASE_URL = os.environ.get(
    "BDF_STUDIO_AMD_ROCM_BASE_URL",
    f"https://repo.radeon.com/rocm/windows/rocm-rel-{AMD_WINDOWS_ROCM_VERSION}",
).rstrip("/")
AMD_WINDOWS_ROCM_SDK_WHEELS = (
    f"{AMD_WINDOWS_ROCM_BASE_URL}/rocm_sdk_core-{AMD_WINDOWS_ROCM_VERSION}-py3-none-win_amd64.whl",
    f"{AMD_WINDOWS_ROCM_BASE_URL}/rocm_sdk_devel-{AMD_WINDOWS_ROCM_VERSION}-py3-none-win_amd64.whl",
    f"{AMD_WINDOWS_ROCM_BASE_URL}/rocm_sdk_libraries_custom-{AMD_WINDOWS_ROCM_VERSION}-py3-none-win_amd64.whl",
    f"{AMD_WINDOWS_ROCM_BASE_URL}/rocm-{AMD_WINDOWS_ROCM_VERSION}.tar.gz",
)
AMD_WINDOWS_ROCM_TORCH_WHEELS = (
    f"{AMD_WINDOWS_ROCM_BASE_URL}/torch-2.9.1%2Brocm{AMD_WINDOWS_ROCM_VERSION}-cp312-cp312-win_amd64.whl",
    f"{AMD_WINDOWS_ROCM_BASE_URL}/torchaudio-2.9.1%2Brocm{AMD_WINDOWS_ROCM_VERSION}-cp312-cp312-win_amd64.whl",
    f"{AMD_WINDOWS_ROCM_BASE_URL}/torchvision-0.24.1%2Brocm{AMD_WINDOWS_ROCM_VERSION}-cp312-cp312-win_amd64.whl",
)
NON_TORCH_GPU_EXTRAS = (
    "librosa>=0.10",
    "pyloudnorm>=0.1.1",
    "faster-whisper>=1.0",
    "demucs>=4.0",
)


def _warn_if_windows_commit_limit_low() -> None:
    """Warn when Windows runs with little/no pagefile, which breaks large-model loading.

    Without paging space the commit limit equals physical RAM, so multi-GB safetensors
    mmap loads fail with os error 1455, CUDA allocations fail despite free VRAM, and
    native code crashes silently. Real Windows 10/11 default to a system-managed
    pagefile, but stripped-down server images sometimes disable it entirely.
    """
    if not is_windows():
        return
    metrics = query_windows_memory_commit(force=True)
    if metrics is None:
        return
    headroom_gb = metrics["pagefile_headroom_gb"]
    if headroom_gb < 8.0:
        print(
            f"WARNING: Windows pagefile headroom is {headroom_gb:.1f}GB; large model loading needs pagefile-backed commit. "
            "Enable a system-managed pagefile (System Properties > Performance > Virtual Memory) or expect "
            "os error 1455 / spurious CUDA out-of-memory failures."
        )


def _probe_onnxruntime_status_subprocess() -> dict[str, object]:
    """Inspect onnxruntime providers and CPU/GPU dist conflict in a child process."""
    probe = (
        "import importlib.metadata, json\n"
        "def has_dist(name):\n"
        "    try:\n"
        "        importlib.metadata.version(name)\n"
        "        return True\n"
        "    except Exception:\n"
        "        return False\n"
        "providers = []\n"
        "try:\n"
        "    import onnxruntime as ort\n"
        "    providers = [str(p) for p in ort.get_available_providers()]\n"
        "except Exception:\n"
        "    providers = []\n"
        "torch_cuda = None\n"
        "try:\n"
        "    import importlib.util, re\n"
        "    from pathlib import Path\n"
        "    spec = importlib.util.find_spec('torch')\n"
        "    if spec and spec.origin:\n"
        "        txt = Path(spec.origin).with_name('version.py').read_text(encoding='utf-8')\n"
        "        m = re.search(r\"^cuda(?::[^=]+)?=\\s*['\\\"]([^'\\\"]+)\", txt, re.M)\n"
        "        if m:\n"
        "            torch_cuda = m.group(1)\n"
        "except Exception:\n"
        "    pass\n"
        "print(json.dumps({\n"
        "    'has_cpu_dist': has_dist('onnxruntime'),\n"
        "    'has_gpu_dist': has_dist('onnxruntime-gpu'),\n"
        "    'has_dml_dist': has_dist('onnxruntime-directml'),\n"
        "    'providers': providers,\n"
        "    'torch_cuda': torch_cuda,\n"
        "}))\n"
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=utf8_subprocess_env(),
            timeout=20,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        if completed.returncode == 0 and completed.stdout.strip():
            return json.loads(completed.stdout.strip().splitlines()[-1])
    except Exception:
        pass
    return {"has_cpu_dist": False, "has_gpu_dist": False, "has_dml_dist": False, "providers": [], "torch_cuda": None}


def _onnxruntime_gpu_requirement(torch_cuda_version: str | None) -> str:
    """Pick the highest compatible onnxruntime-gpu range for the installed CUDA major version."""
    raw = str(torch_cuda_version or "").strip()
    if raw:
        try:
            major = int(raw.split(".", 1)[0])
            if major >= 13:
                return "onnxruntime-gpu>=1.27,<2"
        except ValueError:
            pass
    # onnxruntime-gpu 1.27+ switched its CUDA extras to CUDA 13; 1.20–1.26.x match cu12x wheels.
    return "onnxruntime-gpu>=1.20,<1.27"


def _ensure_nvidia_onnxruntime_gpu(pypi_mirror: str = "") -> bool:
    """Replace shadowed/CPU/DirectML onnxruntime with onnxruntime-gpu on NVIDIA CUDA hosts."""
    if sys.platform not in {"win32", "linux"} or find_nvidia_smi() is None:
        return False
    status = _probe_onnxruntime_status_subprocess()
    providers = list(status.get("providers") or [])
    has_cpu_dist = bool(status.get("has_cpu_dist"))
    has_gpu_dist = bool(status.get("has_gpu_dist"))
    has_dml_dist = bool(status.get("has_dml_dist"))
    has_conflict = (int(has_cpu_dist) + int(has_gpu_dist) + int(has_dml_dist)) > 1
    if "CUDAExecutionProvider" in providers and not has_conflict:
        return False
    torch_cuda = status.get("torch_cuda")
    if has_conflict:
        print("Detected conflicting onnxruntime packages on an NVIDIA GPU host; replacing cleanly with onnxruntime-gpu...")
    else:
        print("Detected non-CUDA onnxruntime on an NVIDIA GPU host; installing onnxruntime-gpu...")
    uninstall_pkgs = [
        pkg
        for pkg, present in (
            ("onnxruntime", has_cpu_dist),
            ("onnxruntime-gpu", has_gpu_dist),
            ("onnxruntime-directml", has_dml_dist),
        )
        if present
    ]
    if uninstall_pkgs:
        pip_uninstall_packages(uninstall_pkgs)
    requirement = _onnxruntime_gpu_requirement(str(torch_cuda) if torch_cuda else None)
    pip_install_packages([requirement], pypi_mirror)
    after = _probe_onnxruntime_status_subprocess()
    after_providers = list(after.get("providers") or [])
    if "CUDAExecutionProvider" not in after_providers:
        print(
            f"Warning: {requirement} installed, but CUDAExecutionProvider is still unavailable "
            f"(providers={after_providers}). Check NVIDIA driver / CUDA runtime compatibility.",
            file=sys.stderr,
        )
    return True


def _ensure_windows_onnxruntime_directml(pypi_mirror: str = "") -> bool:
    """Install onnxruntime-directml on Windows non-NVIDIA hosts so DiffSinger uses DirectML."""
    if not is_windows():
        return False
    status = _probe_onnxruntime_status_subprocess()
    providers = list(status.get("providers") or [])
    has_cpu_dist = bool(status.get("has_cpu_dist"))
    has_gpu_dist = bool(status.get("has_gpu_dist"))
    has_dml_dist = bool(status.get("has_dml_dist"))
    has_conflict = (int(has_cpu_dist) + int(has_gpu_dist) + int(has_dml_dist)) > 1
    if "DmlExecutionProvider" in providers and not has_conflict:
        return False
    print("Ensuring onnxruntime-directml for Windows GPU acceleration...")
    uninstall_pkgs = [
        pkg
        for pkg, present in (
            ("onnxruntime", has_cpu_dist),
            ("onnxruntime-gpu", has_gpu_dist),
            ("onnxruntime-directml", has_dml_dist),
        )
        if present
    ]
    if uninstall_pkgs:
        pip_uninstall_packages(uninstall_pkgs)
    pip_install_packages(["onnxruntime-directml>=1.20,<1.27"], pypi_mirror)
    after = _probe_onnxruntime_status_subprocess()
    after_providers = list(after.get("providers") or [])
    if "DmlExecutionProvider" not in after_providers:
        print(
            f"Warning: onnxruntime-directml installed, but DmlExecutionProvider is unavailable "
            f"(providers={after_providers}).",
            file=sys.stderr,
        )
    return True


def _ensure_windows_rocm_torch(gpu_info: dict[str, object] | None = None) -> bool:
    """Install official AMD ROCm 7.2.1 PyTorch wheels on supported Windows AMD GPUs."""
    if not is_windows():
        return False
    if sys.version_info[:2] != (3, 12):
        raise RuntimeError(
            f"AMD ROCm {AMD_WINDOWS_ROCM_VERSION} PyTorch on Windows requires Python 3.12 "
            f"(current interpreter: {sys.version_info.major}.{sys.version_info.minor})."
        )
    if gpu_info is not None and gpu_info.get("driver_ok") is False:
        raise RuntimeError(
            f"AMD graphics driver {gpu_info.get('driver_version')} is outdated; "
            f"update AMD Adrenalin to {AMD_WINDOWS_MIN_DRIVER} or later before installing."
        )
    probe = _probe_torch_cuda_subprocess()
    if probe.get("cuda") and probe.get("hip"):
        return False
    if probe.get("installed"):
        print("Detected non-ROCm PyTorch on a supported Windows AMD GPU; replacing with AMD ROCm wheels...")
        pip_uninstall_packages(["torch", "torchaudio", "torchvision"])
    print(f"Installing AMD ROCm {AMD_WINDOWS_ROCM_VERSION} SDK wheels for Windows...")
    run(build_pip_command("install", "--no-cache-dir", *AMD_WINDOWS_ROCM_SDK_WHEELS))
    print(f"Installing AMD ROCm {AMD_WINDOWS_ROCM_VERSION} PyTorch wheels for Windows...")
    run(build_pip_command("install", "--no-cache-dir", *AMD_WINDOWS_ROCM_TORCH_WHEELS))
    return True


def _ensure_windows_cuda_torch(torch_index_url: str) -> bool:
    """Install CUDA-enabled PyTorch wheels on Windows NVIDIA machines, replacing CPU-only wheels."""
    if not is_windows() or find_nvidia_smi() is None:
        return False
    probe = _probe_torch_cuda_subprocess()
    if probe.get("cuda"):
        return False
    cpu_torch_installed = bool(probe.get("installed"))
    if cpu_torch_installed:
        print("Detected CPU-only PyTorch on a Windows NVIDIA machine; replacing with CUDA wheels...")
        pip_uninstall_packages(["torch", "torchaudio"])
    torch_pin = WINDOWS_TORCH_PIN
    torchaudio_pin = WINDOWS_TORCHAUDIO_PIN
    print(f"Installing Windows CUDA PyTorch wheels from {torch_index_url}...")
    run(build_pip_command("install", torch_pin, torchaudio_pin, "--index-url", torch_index_url))
    return True


_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class _UnifiedHunk:
    __slots__ = ("old_start", "new_start", "old_lines", "new_lines")

    def __init__(
        self,
        old_start: int,
        new_start: int,
        old_lines: list[str],
        new_lines: list[str],
    ) -> None:
        self.old_start = old_start
        self.new_start = new_start
        self.old_lines = old_lines
        self.new_lines = new_lines


class _FilePatch:
    __slots__ = ("rel_path", "hunks")

    def __init__(self, rel_path: str, hunks: list[_UnifiedHunk]) -> None:
        self.rel_path = rel_path
        self.hunks = hunks


def _strip_diff_prefix(raw_header: str) -> str:
    path_part = raw_header.split("\t", 1)[0].strip()
    if path_part.startswith(("a/", "b/")):
        return path_part[2:]
    return path_part


def _parse_unified_diff(patch_text: str) -> list[_FilePatch]:
    lines = patch_text.splitlines()
    file_patches: list[_FilePatch] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if line.startswith("--- ") and idx + 1 < len(lines) and lines[idx + 1].startswith("+++ "):
            old_path = _strip_diff_prefix(lines[idx][4:])
            new_path = _strip_diff_prefix(lines[idx + 1][4:])
            rel_path = new_path if new_path != "/dev/null" else old_path
            idx += 2
            hunks: list[_UnifiedHunk] = []
            while idx < len(lines):
                header_match = _HUNK_HEADER_RE.match(lines[idx])
                if not header_match:
                    if lines[idx].startswith(("diff --git ", "--- ")):
                        break
                    idx += 1
                    continue
                old_start = int(header_match.group(1))
                old_rem = int(header_match.group(2)) if header_match.group(2) is not None else 1
                new_start = int(header_match.group(3))
                new_rem = int(header_match.group(4)) if header_match.group(4) is not None else 1
                idx += 1
                old_lines: list[str] = []
                new_lines: list[str] = []
                while idx < len(lines) and (old_rem > 0 or new_rem > 0):
                    hline = lines[idx]
                    if hline.startswith("\\ No newline at end of file"):
                        idx += 1
                        continue
                    prefix = hline[:1]
                    body = hline[1:] if hline else ""
                    if prefix == " " or hline == "":
                        old_lines.append(body)
                        new_lines.append(body)
                        old_rem -= 1
                        new_rem -= 1
                    elif prefix == "-":
                        old_lines.append(body)
                        old_rem -= 1
                    elif prefix == "+":
                        new_lines.append(body)
                        new_rem -= 1
                    else:
                        break
                    idx += 1
                hunks.append(_UnifiedHunk(old_start, new_start, old_lines, new_lines))
            if rel_path and hunks:
                file_patches.append(_FilePatch(rel_path=rel_path, hunks=hunks))
            continue
        idx += 1
    return file_patches


def _find_hunk_index(
    file_lines: list[str],
    src_lines: list[str],
    hint: int,
    min_pos: int,
) -> int | None:
    if not src_lines:
        return max(min_pos, min(hint, len(file_lines)))
    max_start = len(file_lines) - len(src_lines)
    if max_start < min_pos:
        return None
    clamped_hint = max(min_pos, min(hint, max_start))
    span = max(clamped_hint - min_pos, max_start - clamped_hint)
    for ignore_ws in (False, True):
        for offset in range(span + 1):
            candidates = [clamped_hint + offset]
            if offset > 0:
                candidates.append(clamped_hint - offset)
            for pos in candidates:
                if pos < min_pos or pos > max_start:
                    continue
                window = file_lines[pos : pos + len(src_lines)]
                if ignore_ws:
                    matched = all(a.rstrip() == b.rstrip() for a, b in zip(window, src_lines, strict=True))
                else:
                    matched = window == src_lines
                if matched:
                    return pos
    return None


def _apply_hunks_to_lines(
    lines: list[str],
    hunks: list[_UnifiedHunk],
    *,
    reverse: bool = False,
) -> list[str] | None:
    result = list(lines)
    delta = 0
    min_pos = 0
    for hunk in hunks:
        src = hunk.new_lines if reverse else hunk.old_lines
        dst = hunk.old_lines if reverse else hunk.new_lines
        raw_start = hunk.new_start if reverse else hunk.old_start
        hint = max(min_pos, raw_start - 1 + delta) if raw_start > 0 else min_pos
        pos = _find_hunk_index(result, src, hint, min_pos)
        if pos is None:
            return None
        result[pos : pos + len(src)] = dst
        delta += len(dst) - len(src)
        min_pos = pos + len(dst)
    return result


def _resolve_patch_targets(repo: Path, patch: Path) -> list[tuple[_FilePatch, Path]]:
    file_patches = _parse_unified_diff(patch.read_text(encoding="utf-8", errors="replace"))
    if not file_patches:
        raise RuntimeError(f"No valid diff hunks parsed from {patch}")

    repo_root = repo.resolve()
    targets: list[tuple[_FilePatch, Path]] = []
    for entry in file_patches:
        rel = Path(entry.rel_path)
        if rel.is_absolute() or ".." in rel.parts or (len(entry.rel_path) >= 2 and entry.rel_path[1] == ":"):
            raise RuntimeError(f"Unsafe patch path in {patch}: {entry.rel_path!r}")
        target = (repo / rel).resolve()
        if target != repo_root and not target.is_relative_to(repo_root):
            raise RuntimeError(f"Patch target escapes {repo}: {entry.rel_path!r}")
        targets.append((entry, target))
    return targets


def _is_patch_applied_python(repo: Path, patch: Path) -> bool:
    for entry, target in _resolve_patch_targets(repo, patch):
        if not target.is_file():
            return False
        raw_text = target.read_bytes().decode("utf-8", errors="replace")
        if _apply_hunks_to_lines(raw_text.splitlines(), entry.hunks, reverse=True) is None:
            return False
    return True


def _is_patch_applied(repo: Path, patch: Path, git_exe: str | None) -> bool:
    if git_exe is not None and (repo / ".git").exists():
        try:
            reverse = _git_apply_check(repo, patch, reverse=True, git_exe=git_exe)
            if reverse.returncode == 0:
                return True
            reverse_ws = _git_apply_check(repo, patch, reverse=True, ignore_whitespace=True, git_exe=git_exe)
            if reverse_ws.returncode == 0:
                return True
        except FileNotFoundError:
            pass
    return _is_patch_applied_python(repo, patch)


def _apply_unified_patch_python(repo: Path, patch: Path) -> None:
    targets = _resolve_patch_targets(repo, patch)

    staged_writes: list[tuple[Path, str]] = []
    forward_ok = True
    for entry, target in targets:
        if not target.is_file():
            forward_ok = False
            break
        raw_text = target.read_bytes().decode("utf-8", errors="replace")
        newline = "\r\n" if "\r\n" in raw_text else "\n"
        had_trailing_nl = raw_text.endswith(("\n", "\r"))
        updated = _apply_hunks_to_lines(raw_text.splitlines(), entry.hunks, reverse=False)
        if updated is None:
            forward_ok = False
            break
        serialized = newline.join(updated) + (newline if updated and had_trailing_nl else "")
        staged_writes.append((target, serialized))

    if forward_ok:
        for target, serialized in staged_writes:
            target.write_bytes(serialized.encode("utf-8"))
        print(f"Applied compatibility patch (pure Python): {patch.name}")
        return

    if _is_patch_applied_python(repo, patch):
        print(f"Compatibility patch already applied: {patch.name}")
        return

    raise RuntimeError(f"Cannot apply {patch} to {repo} via pure-Python patch fallback")


def _git_apply_check(
    repo: Path,
    patch: Path,
    *,
    reverse: bool = False,
    ignore_whitespace: bool = False,
    git_exe: str = "git",
) -> subprocess.CompletedProcess:
    cmd = [git_exe, "apply", "--check"]
    if reverse:
        cmd.append("--reverse")
    if ignore_whitespace:
        cmd.extend(["--ignore-space-change", "--ignore-whitespace"])
    cmd.append(str(patch))
    return subprocess.run(
        cmd,
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_GIT_LOCAL_TIMEOUT_S,
        check=False,
    )


def apply_git_patch(repo: Path, patch: Path) -> None:
    """Apply a downstream compatibility patch once to a cloned upstream source tree."""
    git_exe = find_git()
    if git_exe is None:
        _apply_unified_patch_python(repo, patch)
        return
    try:
        forward = _git_apply_check(repo, patch, git_exe=git_exe)
        if forward.returncode == 0:
            run([git_exe, "apply", str(patch)], cwd=repo, timeout=_GIT_LOCAL_TIMEOUT_S)
            print(f"Applied compatibility patch: {patch.name}")
            return
        forward_ws = _git_apply_check(repo, patch, ignore_whitespace=True, git_exe=git_exe)
        if forward_ws.returncode == 0:
            run(
                [git_exe, "apply", "--ignore-space-change", "--ignore-whitespace", str(patch)],
                cwd=repo,
                timeout=_GIT_LOCAL_TIMEOUT_S,
            )
            print(f"Applied compatibility patch: {patch.name}")
            return
        reverse = _git_apply_check(repo, patch, reverse=True, git_exe=git_exe)
        if reverse.returncode == 0 or _git_apply_check(repo, patch, reverse=True, ignore_whitespace=True, git_exe=git_exe).returncode == 0:
            print(f"Compatibility patch already applied: {patch.name}")
            return
    except FileNotFoundError:
        _apply_unified_patch_python(repo, patch)
        return
    if not (repo / ".git").exists():
        _apply_unified_patch_python(repo, patch)
        return
    raise RuntimeError(
        f"Cannot apply {patch} to {repo}. forward: {forward.stderr.strip()} reverse: {reverse.stderr.strip()}"
    )


def apply_git_patch_stack(repo: Path, patches: list[Path]) -> None:
    """Apply an ordered stack of overlapping compatibility patches idempotently."""
    if not patches:
        return
    git_exe = find_git()
    start_idx = 0
    for idx in range(len(patches) - 1, -1, -1):
        if _is_patch_applied(repo, patches[idx], git_exe):
            print(f"Compatibility patch stack already applied through: {patches[idx].name}")
            start_idx = idx + 1
            break

    if start_idx >= len(patches):
        return

    try:
        for patch in patches[start_idx:]:
            apply_git_patch(repo, patch)
    except RuntimeError:
        if git_exe is None or not (repo / ".git").exists():
            raise
        rel_paths = sorted(
            {
                entry.rel_path
                for patch in patches
                for entry, _target in _resolve_patch_targets(repo, patch)
            }
        )
        if not rel_paths:
            raise
        print(
            "Detected conflicting patch state in upstream checkout; "
            f"restoring clean upstream files ({', '.join(rel_paths)}) and re-applying patch stack..."
        )
        run([git_exe, "checkout", "--", *rel_paths], cwd=repo, timeout=_GIT_LOCAL_TIMEOUT_S)
        for patch in patches:
            apply_git_patch(repo, patch)


def ensure_nltk_g2p_data() -> None:
    """Install the small NLTK tagger and lexicon payloads required by SoulX English G2P."""
    import nltk

    resources = [
        ("taggers/averaged_perceptron_tagger_eng", "averaged_perceptron_tagger_eng"),
        ("taggers/averaged_perceptron_tagger", "averaged_perceptron_tagger"),
        ("corpora/cmudict", "cmudict"),
    ]
    for resource_path, package_name in resources:
        try:
            nltk.data.find(resource_path)
            print(f"NLTK resource present: {resource_path}")
        except LookupError:
            if not nltk.download(package_name, quiet=True):
                raise RuntimeError(f"Unable to download NLTK resource: {resource_path}") from None
            print(f"Downloaded NLTK resource: {resource_path}")


def _verify_scientific_abi_subprocess() -> tuple[bool, str]:
    code = (
        "import sys, numpy, scipy, scipy.stats; "
        "assert not numpy.__version__.startswith('1.'), f'numpy {numpy.__version__} < 2.0'; "
        "print(numpy.__version__, scipy.__version__)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=utf8_subprocess_env(),
        check=False,
    )
    detail = (proc.stderr or proc.stdout).strip()
    return proc.returncode == 0, detail


def _ensure_scientific_abi_or_repair(pypi_mirror: str = "") -> None:
    ok, detail = _verify_scientific_abi_subprocess()
    if ok:
        return
    print(f"Detected NumPy/SciPy binary incompatibility ({detail}); attempting automatic repair...")
    pip_install_packages(["--upgrade", "numpy>=2.0,<2.6", "scipy>=1.15.3", "numba>=0.63.1"], pypi_mirror)
    ok_after, detail_after = _verify_scientific_abi_subprocess()
    if not ok_after:
        raise RuntimeError(
            f"NumPy/SciPy binary compatibility check failed ({detail_after}). "
            "Close BDF Studio completely and re-run start.bat so locked Windows .pyd files can be repaired automatically."
        )


def _ensure_nltk_g2p_data_subprocess() -> None:
    code = (
        "import sys, nltk\n"
        "for resource, pkg in [('taggers/averaged_perceptron_tagger_eng', 'averaged_perceptron_tagger_eng'), ('taggers/averaged_perceptron_tagger', 'averaged_perceptron_tagger'), ('corpora/cmudict', 'cmudict')]:\n"
        "    try:\n"
        "        nltk.data.find(resource)\n"
        "        print(f'NLTK resource present: {resource}')\n"
        "    except LookupError:\n"
        "        if not nltk.download(pkg, quiet=True):\n"
        "            print(f'Unable to download NLTK resource: {resource}', file=sys.stderr)\n"
        "            raise SystemExit(1)\n"
        "        print(f'Downloaded NLTK resource: {resource}')\n"
    )
    run([sys.executable, "-c", code])


def _check_windows_python_profile_compat(
    profile: str,
    install_deps: bool,
    allow_py313: bool,
    *,
    win: bool | None = None,
    version_info: tuple[int, ...] | None = None,
) -> str | None:
    """Block unsupported Windows Python 3.13+ full-suite wheel builds unless explicitly overridden."""
    on_windows = is_windows() if win is None else bool(win)
    ver = tuple(version_info) if version_info is not None else tuple(sys.version_info[:2])
    if on_windows and profile == "full" and install_deps and not allow_py313 and ver >= (3, 13):
        return (
            f"Python {ver[0]}.{ver[1]} on Windows is not supported for `--profile full --install-deps` "
            "(upstream ACE-Step dependencies such as nano-vllm lack prebuilt cp313 Windows wheels). "
            "Use Python 3.11 or 3.12 (recommended), run `--profile vocal --install-deps` for SoulX-Singer + DiffSinger, "
            "or pass `--allow-py313` to attempt source compilation anyway."
        )
    return None


def _check_preflight_hardware_requirements(profile: str, target_dir: Path | None = None) -> dict[str, object]:
    """Check free disk space and GPU VRAM before downloading multi-GB model weights."""
    min_disk_gb = 8.0 if profile == "vocal" else 25.0
    min_vram_gb = 6.0 if profile == "vocal" else 8.0
    check_path = target_dir or ROOT
    if not check_path.exists():
        check_path = check_path.parent if check_path.parent.exists() else ROOT
    free_disk_gb: float | None = None
    try:
        usage = shutil.disk_usage(check_path)
        free_disk_gb = round(usage.free / (1024 ** 3), 2)
        if free_disk_gb < min_disk_gb:
            print(
                f"WARNING: Low free disk space ({free_disk_gb:.1f} GB available; "
                f"profile '{profile}' recommends at least {min_disk_gb:.0f} GB)."
            )
    except OSError:
        pass
    vram_total_gb: float | None = None
    try:
        from bdf_studio.engines.vram import query_cuda_visible_nvidia_gpu

        gpu = query_cuda_visible_nvidia_gpu()
        if gpu is not None and gpu.get("total_gb") is not None:
            vram_total_gb = round(float(gpu["total_gb"]), 2)
            if vram_total_gb < min_vram_gb:
                print(
                    f"WARNING: Detected GPU VRAM ({vram_total_gb:.1f} GB) is below the "
                    f"{min_vram_gb:.0f} GB recommendation for profile '{profile}'."
                )
    except Exception:
        pass
    return {
        "profile": profile,
        "free_disk_gb": free_disk_gb,
        "min_disk_gb": min_disk_gb,
        "vram_total_gb": vram_total_gb,
        "min_vram_gb": min_vram_gb,
    }


def _emit_step(index: int, total: int, message: str) -> None:
    print(f"[BDF_STUDIO_STEP {index}/{total}] {message}", flush=True)


_ENGINE_BASE_EXCLUDED_PKGS = frozenset({
    "onnxruntime",
    "onnxruntime-gpu",
    "onnxruntime-directml",
    "fastapi",
    "uvicorn",
    "mcp",
})


def _requirement_pkg_name(spec: str) -> str:
    raw = str(spec or "").strip().split(";", 1)[0]
    match = _REQ_LINE_RE.match(raw)
    name = match.group("pkg") if match else raw
    return name.lower().replace("_", "-").split("[", 1)[0].strip()


def _load_engine_base_dependencies(app_root: Path) -> list[str]:
    """Read worker-required base packages from pyproject.toml while excluding web/CPU-ORT packages."""
    pyproject_path = Path(app_root) / "pyproject.toml"
    if not pyproject_path.is_file():
        return []
    deps: list[str] = []
    try:
        import tomllib

        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        raw_deps = data.get("project", {}).get("dependencies", [])
        if isinstance(raw_deps, list):
            deps = [str(item).strip() for item in raw_deps if str(item).strip()]
    except Exception:
        text = pyproject_path.read_text(encoding="utf-8")
        block = re.search(r"^dependencies\s*=\s*\[(.*?)\]", text, re.S | re.M)
        if block:
            deps = re.findall(r'"([^"]+)"|\'([^\']+)\'', block.group(1))
            deps = [(a or b).strip() for a, b in deps if (a or b).strip()]
    filtered: list[str] = []
    for dep in deps:
        if _requirement_pkg_name(dep) in _ENGINE_BASE_EXCLUDED_PKGS:
            continue
        filtered.append(dep)
    return filtered


def _read_app_version(app_root: Path) -> str:
    pyproject_path = Path(app_root) / "pyproject.toml"
    if not pyproject_path.is_file():
        return ""
    try:
        import tomllib

        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        return str(data.get("project", {}).get("version") or "").strip()
    except Exception:
        return ""


def _apply_bootstrap_cache_env(cache_dir_raw: str) -> None:
    text = str(cache_dir_raw or "").strip()
    if not text:
        return
    base = Path(text).expanduser().resolve()
    for sub, env_key in (("pip", "PIP_CACHE_DIR"), ("hf", "HF_HOME"), ("torch", "TORCH_HOME")):
        folder = base / sub
        folder.mkdir(parents=True, exist_ok=True)
        os.environ[env_key] = str(folder)


def main() -> int:
    _warn_if_windows_commit_limit_low()
    parser = argparse.ArgumentParser(description="Clone/download the real open-source BDF Studio engines")
    parser.add_argument(
        "--profile",
        choices=("vocal", "full"),
        default="full",
        help="install scope: 'vocal' installs SoulX-Singer only; 'full' installs SoulX-Singer + ACE-Step 1.5",
    )
    parser.add_argument("--vocal-only", action="store_true", help="shortcut for --profile vocal")
    parser.add_argument("--install-deps", action="store_true", help="install upstream Python requirements")
    parser.add_argument(
        "--app-root",
        default="",
        help="application root containing pyproject.toml and scripts/patches (defaults to repo root)",
    )
    parser.add_argument(
        "--external-dir",
        default="",
        help="directory for cloned engine repos and downloaded model checkpoints",
    )
    parser.add_argument(
        "--cache-dir",
        default="",
        help="directory for pip/Hugging Face/PyTorch download caches",
    )
    parser.add_argument(
        "--no-editable-self",
        action="store_true",
        help="install engine dependencies into an isolated interpreter without installing bdf-studio itself",
    )
    parser.add_argument(
        "--manifest-path",
        default="",
        help="write bdf_engine_env.json manifest to this path upon completion",
    )
    parser.add_argument(
        "--allow-py313",
        action="store_true",
        help="allow `--profile full --install-deps` on Windows Python 3.13+ (experimental source builds)",
    )
    parser.add_argument("--hf-endpoint", default=os.environ.get("HF_ENDPOINT", ""), help="Hugging Face endpoint/mirror")
    parser.add_argument("--pypi-mirror", default=os.environ.get("PIP_INDEX_URL", ""))
    parser.add_argument(
        "--torch-index-url",
        default=os.environ.get("BDF_STUDIO_TORCH_INDEX_URL", os.environ.get("BDF_STUDIO_TORCH_INDEX_URL", "https://download.pytorch.org/whl/cu128")),
        help="PyTorch CUDA wheel index used on Windows NVIDIA GPUs when torch CUDA is absent",
    )
    parser.add_argument("--skip-cuda-torch", action="store_true", help="skip automatic Windows CUDA PyTorch wheel installation")
    parser.add_argument(
        "--ensure-ort-gpu",
        action="store_true",
        help="only verify/repair onnxruntime-gpu on NVIDIA GPU hosts (remove conflicting CPU onnxruntime)",
    )
    parser.add_argument(
        "--ensure-ort-dml",
        action="store_true",
        help="only verify/repair onnxruntime-directml on Windows AMD/Intel GPU hosts",
    )
    parser.add_argument(
        "--allow-unsupported-amd",
        action="store_true",
        help="bypass Windows legacy AMD/Intel GPU preflight gate during dependency installation",
    )
    args = parser.parse_args()

    app_root = Path(args.app_root).expanduser().resolve() if args.app_root else ROOT
    _apply_bootstrap_cache_env(args.cache_dir)
    if args.external_dir:
        ext_dir = Path(args.external_dir).expanduser().resolve()
    else:
        from bdf_studio.core.engine_env import external_dir as resolve_external_dir

        ext_dir = resolve_external_dir()

    if args.ensure_ort_gpu:
        _ensure_nvidia_onnxruntime_gpu(args.pypi_mirror)
        return 0
    if args.ensure_ort_dml:
        _emit_step(1, 1, "Enabling DiffSinger DirectML GPU acceleration")
        _ensure_windows_onnxruntime_directml(args.pypi_mirror)
        return 0

    profile = "vocal" if (args.vocal_only or args.profile == "vocal") else "full"
    _check_preflight_hardware_requirements(profile, ext_dir)
    compat_error = _check_windows_python_profile_compat(profile, args.install_deps, args.allow_py313)
    if compat_error:
        print(f"Error: {compat_error}", file=sys.stderr)
        return 2

    host_gpu = detect_primary_gpu() if args.install_deps else None
    rocm_windows = bool(
        is_windows()
        and host_gpu is not None
        and host_gpu.get("vendor") == "amd"
        and host_gpu.get("rocm_supported")
    )
    if args.install_deps and is_windows() and host_gpu is not None and host_gpu.get("vendor") != "nvidia":
        if rocm_windows and host_gpu.get("driver_ok") is False:
            print(
                f"Error: AMD graphics driver {host_gpu.get('driver_version')} is below {AMD_WINDOWS_MIN_DRIVER}. "
                "Update AMD Adrenalin before installing AI engines.",
                file=sys.stderr,
            )
            return 2
        if not rocm_windows and not args.allow_unsupported_amd:
            print(
                f"Error: {host_gpu.get('name') or 'Current GPU'} supports DiffSinger DirectML acceleration, "
                "but SoulX-Singer and ACE-Step 1.5 are not supported on this GPU.",
                file=sys.stderr,
            )
            return 2
    total_steps = (4 if args.install_deps else 3) if profile == "vocal" else (7 if args.install_deps else 6)
    step = 0

    def next_step(message: str) -> None:
        nonlocal step
        step += 1
        _emit_step(step, total_steps, message)

    if args.hf_endpoint:
        os.environ["HF_ENDPOINT"] = args.hf_endpoint

    if args.install_deps and args.no_editable_self:
        base_deps = _load_engine_base_dependencies(app_root)
        if base_deps:
            print(f"Installing {len(base_deps)} isolated engine base dependencies from pyproject.toml...")
            pip_install_packages(base_deps, args.pypi_mirror)

    next_step("Cloning/updating SoulX-Singer engine source")
    soulx = ensure_soulx_source(ext_dir)
    print(f"SoulX-Singer source: {soulx}")
    apply_git_patch_stack(
        soulx,
        [
            app_root / "scripts/patches/soulx_transformers_position_embeddings.patch",
            app_root / "scripts/patches/soulx_sdpa_and_infer_speedup.patch",
        ],
    )
    apply_git_patch_stack(soulx, [app_root / "scripts/patches/soulx_english_asr_fallback.patch"])

    acestep: Path | None = None
    if profile == "full":
        next_step("Cloning/updating ACE-Step 1.5 engine source")
        acestep = ensure_acestep_source(ext_dir)
        print(f"ACE-Step source: {acestep}")
        apply_git_patch(acestep, app_root / "scripts/patches/acestep_cuda_dtype_override.patch")

    if args.install_deps:
        next_step("Installing Python engine dependencies")
        if rocm_windows:
            if not args.skip_cuda_torch:
                _ensure_windows_rocm_torch(host_gpu)
            # Install non-torch GPU extras without letting pip overwrite AMD ROCm PyTorch.
            pip_install_packages(list(NON_TORCH_GPU_EXTRAS), args.pypi_mirror)
            pip_install(soulx / "requirements.txt", args.pypi_mirror, rocm_windows=True)
            if profile == "full" and acestep is not None:
                rocm_req = acestep / "requirements-rocm.txt"
                acestep_req = rocm_req if rocm_req.is_file() else (acestep / "requirements.txt")
                pip_install(acestep_req, args.pypi_mirror, rocm_windows=True)
                pip_install_packages(["diskcache", "diffusers", "pytorch-wavelets>=1.3.0", "pywavelets>=1.9.0", "toml", "typer", "safetensors"], args.pypi_mirror)
            pip_install_packages(["unicode-rbnf>=2.4.0,<3", "sentence-stream>=1.2.1,<2", "g2pW>=0.1.1,<1"], args.pypi_mirror)
            _ensure_scientific_abi_or_repair(args.pypi_mirror)
            _ensure_windows_onnxruntime_directml(args.pypi_mirror)
            _ensure_nltk_g2p_data_subprocess()
        else:
            if not args.skip_cuda_torch:
                _ensure_windows_cuda_torch(args.torch_index_url)
            if args.no_editable_self:
                pip_install_packages(list(NON_TORCH_GPU_EXTRAS), args.pypi_mirror)
                if sys.platform == "linux":
                    pip_install_packages(["nvidia-cublas-cu12", "nvidia-cudnn-cu12"], args.pypi_mirror)
            else:
                install_cmd = build_pip_command("install", "-e", ".[gpu]", *_pip_mirror_args(args.pypi_mirror))
                run(install_cmd, cwd=app_root)
            pip_install(soulx / "requirements.txt", args.pypi_mirror)
            if profile == "full" and acestep is not None:
                pip_install(acestep / "requirements.txt", args.pypi_mirror)
                # ACE-Step's pyproject declares these inference modules, but its pip
                # requirements.txt currently omits them. BDF Studio runs the source-tree CLI
                # rather than installing the Python<3.13-constrained upstream package,
                # so install the missing runtime dependencies explicitly.
                pip_install_packages(["diskcache", "pytorch-wavelets>=1.3.0", "pywavelets>=1.9.0"], args.pypi_mirror)
            # Piper Chinese voices require unicode-rbnf, sentence-stream, and g2pW data tables
            # (g2pW pulls CPU onnxruntime, so run _ensure_nvidia_onnxruntime_gpu strictly afterwards).
            pip_install_packages(["unicode-rbnf>=2.4.0,<3", "sentence-stream>=1.2.1,<2", "g2pW>=0.1.1,<1"], args.pypi_mirror)
            _ensure_scientific_abi_or_repair(args.pypi_mirror)
            _ensure_nvidia_onnxruntime_gpu(args.pypi_mirror)
            _ensure_nltk_g2p_data_subprocess()

    next_step("Downloading SoulX-Singer vocal model checkpoints")
    download_hf("Soul-AILab/SoulX-Singer", soulx / "pretrained_models/SoulX-Singer", endpoint=args.hf_endpoint or None)
    next_step("Downloading SoulX-Singer preprocess checkpoints")
    download_hf(
        "Soul-AILab/SoulX-Singer-Preprocess",
        soulx / "pretrained_models/SoulX-Singer-Preprocess",
        endpoint=args.hf_endpoint or None,
    )
    if profile == "full" and acestep is not None:
        next_step("Downloading ACE-Step 1.5 main checkpoints")
        download_hf("ACE-Step/Ace-Step1.5", acestep / "checkpoints", endpoint=args.hf_endpoint or None)
        next_step("Downloading ACE-Step 1.5 base checkpoints")
        # Vocal2BGM/complete requires the base DiT variant rather than the turbo-only main snapshot.
        download_hf(
            "ACE-Step/acestep-v15-base",
            acestep / "checkpoints/acestep-v15-base",
            endpoint=args.hf_endpoint or None,
        )
        synced = sync_acestep_model_code(acestep)
        if synced:
            print("Synchronized ACE-Step checkpoint model code:", ", ".join(synced))

    if args.manifest_path and args.install_deps:
        from bdf_studio.core.engine_env import write_engine_manifest

        ort_status = _probe_onnxruntime_status_subprocess()
        providers = list(ort_status.get("providers") or [])
        if rocm_windows:
            gpu_backend = "rocm"
        elif "CUDAExecutionProvider" in providers:
            gpu_backend = "cuda"
        elif "DmlExecutionProvider" in providers:
            gpu_backend = "directml"
        else:
            gpu_backend = "cpu"
        manifest_target = Path(args.manifest_path).expanduser().resolve()
        written = write_engine_manifest(
            manifest_target.parent,
            profile=profile,
            gpu_backend=gpu_backend,
            app_version=_read_app_version(app_root),
            filename=manifest_target.name,
        )
        print(f"Wrote engine environment manifest: {written}")

    if not shutil.which("ffmpeg"):
        print(f"Warning: ffmpeg not found in PATH ({ffmpeg_install_hint('librubberband & libass')})")
    if profile == "vocal":
        print("SoulX-Singer vocal engine sources and public weights are installed.")
    else:
        print("Real engine sources and public weights are installed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
