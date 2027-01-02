"""Cross-vendor GPU hardware, VRAM, and AMD ROCm Windows compatibility detection."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from bdf_studio.core.platform_utils import (
    env_get,
    find_nvidia_smi,
    is_windows,
    subprocess_no_window_kwargs,
)

# Official AMD ROCm 7.2.1 PyTorch on Windows prerequisites
# (https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/docs/install/installrad/windows/install-pytorch.html)
AMD_WINDOWS_ROCM_VERSION = "7.2.1"
AMD_WINDOWS_MIN_DRIVER = "26.2.2"
AMD_WINDOWS_DRIVER_URL_EN = "https://www.amd.com/en/support/download/drivers.html"
AMD_WINDOWS_DRIVER_URL_ZH = "https://www.amd.com/zh-cn/support/download/drivers.html"

PCI_VENDOR_NVIDIA = 0x10DE
PCI_VENDOR_AMD = 0x1002
PCI_VENDOR_INTEL = 0x8086
PCI_VENDOR_MICROSOFT = 0x1414

_DXGI_ADAPTER_FLAG_SOFTWARE = 2
_DXGI_MEMORY_SEGMENT_GROUP_LOCAL = 0

# Official AMD ROCm 7.2.1 Windows PyTorch supported Radeon GPUs and Ryzen AI APUs:
# - Radeon RX 9000 Series (RDNA 4) & Radeon AI PRO R9000 Series
# - Selected Radeon RX 7000 Series (RDNA 3: 7900 XTX/XT/GRE, 7800 XT, 7700 XT/7700, PRO W7900/W7800/W7700)
# - Ryzen AI Max 300 / AI 300 / AI 400 integrated graphics (Radeon 8060S/8050S/8040S/890M/880M)
_AMD_ROCM_WIN_SUPPORTED_PATTERNS = (
    re.compile(r"\bradeon(?:\(tm\)|™)?\s+rx\s+9\d{3}\b", re.IGNORECASE),
    re.compile(r"\bradeon(?:\(tm\)|™)?\s+ai\s+pro\s+r9\d{3}\b", re.IGNORECASE),
    re.compile(r"\bradeon(?:\(tm\)|™)?\s+rx\s+7900\b", re.IGNORECASE),
    re.compile(r"\bradeon(?:\(tm\)|™)?\s+rx\s+7800\b", re.IGNORECASE),
    re.compile(r"\bradeon(?:\(tm\)|™)?\s+rx\s+7700\b", re.IGNORECASE),
    re.compile(r"\bradeon(?:\(tm\)|™)?\s+pro\s+w7[789]00\b", re.IGNORECASE),
    re.compile(r"\bradeon(?:\(tm\)|™)?\s+(?:8060s|8050s|8040s|890m|880m)\b", re.IGNORECASE),
)

_AMD_SOFTWARE_ADAPTER_RE = re.compile(
    r"microsoft\s+basic\s+render|llvmpipe|swiftshader|warp",
    re.IGNORECASE,
)


def vendor_from_pci_id(vendor_id: int, name: str = "") -> str:
    if vendor_id == PCI_VENDOR_NVIDIA:
        return "nvidia"
    if vendor_id == PCI_VENDOR_AMD:
        return "amd"
    if vendor_id == PCI_VENDOR_INTEL:
        return "intel"
    lowered = str(name or "").lower()
    if any(tok in lowered for tok in ("nvidia", "geforce", "rtx", "gtx", "quadro", "tesla")):
        return "nvidia"
    if any(tok in lowered for tok in ("amd", "radeon", "advanced micro devices")):
        return "amd"
    if any(tok in lowered for tok in ("intel", "arc", "iris", "uhd graphics")):
        return "intel"
    return "other"


def parse_version_tuple(raw: str | None) -> tuple[int, ...] | None:
    text = str(raw or "").strip()
    if not text:
        return None
    match = re.search(r"(\d+(?:\.\d+)+)", text)
    if not match:
        return None
    try:
        return tuple(int(part) for part in match.group(1).split("."))
    except ValueError:
        return None


def is_amd_driver_rocm_ready(
    adrenalin_version: str | None,
    *,
    min_version: str = AMD_WINDOWS_MIN_DRIVER,
) -> bool | None:
    """Return True/False when Adrenalin version can be compared, or None when unknown."""
    current = parse_version_tuple(adrenalin_version)
    required = parse_version_tuple(min_version)
    if current is None or required is None:
        return None
    length = max(len(current), len(required))
    cur_pad = current + (0,) * (length - len(current))
    req_pad = required + (0,) * (length - len(required))
    return cur_pad >= req_pad


def is_amd_gpu_rocm_windows_supported(name: str | None) -> bool:
    """Return True when an AMD GPU model is on the AMD ROCm 7.2.1 Windows support matrix."""
    if str(env_get("BDF_STUDIO_FORCE_AMD_ROCM", "") or "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    text = str(name or "").strip()
    if not text:
        return False
    return any(pattern.search(text) for pattern in _AMD_ROCM_WIN_SUPPORTED_PATTERNS)


def _is_software_adapter(name: str, vendor_id: int, flags: int) -> bool:
    if flags & _DXGI_ADAPTER_FLAG_SOFTWARE:
        return True
    if vendor_id == PCI_VENDOR_MICROSOFT:
        return True
    return bool(_AMD_SOFTWARE_ADAPTER_RE.search(name or ""))


def query_windows_dxgi_adapters() -> list[dict[str, Any]]:
    """Enumerate Windows GPU adapters and live VRAM via native DXGI COM (no subprocess)."""
    if not is_windows():
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class LUID(ctypes.Structure):
            _fields_ = [
                ("LowPart", wintypes.DWORD),
                ("HighPart", wintypes.LONG),
            ]

        class DXGI_ADAPTER_DESC1(ctypes.Structure):
            _fields_ = [
                ("Description", wintypes.WCHAR * 128),
                ("VendorId", wintypes.UINT),
                ("DeviceId", wintypes.UINT),
                ("SubSysId", wintypes.UINT),
                ("Revision", wintypes.UINT),
                ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t),
                ("AdapterLuid", LUID),
                ("Flags", wintypes.UINT),
            ]

        class DXGI_QUERY_VIDEO_MEMORY_INFO(ctypes.Structure):
            _fields_ = [
                ("Budget", ctypes.c_uint64),
                ("CurrentUsage", ctypes.c_uint64),
                ("AvailableForReservation", ctypes.c_uint64),
                ("CurrentReservation", ctypes.c_uint64),
            ]

        iid_factory1 = GUID(
            0x770AAE78,
            0xF26F,
            0x4DBA,
            (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87),
        )
        iid_adapter3 = GUID(
            0x645967A4,
            0x1392,
            0x4310,
            (ctypes.c_ubyte * 8)(0xA7, 0x98, 0x80, 0x53, 0xCE, 0x3E, 0x93, 0xFD),
        )

        dxgi = ctypes.WinDLL("dxgi")
        create_factory1 = dxgi.CreateDXGIFactory1
        create_factory1.argtypes = [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        create_factory1.restype = ctypes.c_long

        factory_ptr = ctypes.c_void_p()
        hr = create_factory1(ctypes.byref(iid_factory1), ctypes.byref(factory_ptr))
        if hr < 0 or not factory_ptr.value:
            return []

        def _vtable_ptr(com_ptr: ctypes.c_void_p) -> ctypes.POINTER(ctypes.c_void_p):
            return ctypes.cast(com_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents

        def _release(com_ptr: ctypes.c_void_p) -> None:
            if not com_ptr.value:
                return
            vtable = _vtable_ptr(com_ptr)
            release_fn = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtable[2])
            release_fn(com_ptr)

        adapters: list[dict[str, Any]] = []
        gib = float(1024**3)
        try:
            factory_vtable = _vtable_ptr(factory_ptr)
            enum_adapters1 = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                wintypes.UINT,
                ctypes.POINTER(ctypes.c_void_p),
            )(factory_vtable[12])

            idx = 0
            while idx < 32:
                adapter_ptr = ctypes.c_void_p()
                hr_enum = enum_adapters1(factory_ptr, idx, ctypes.byref(adapter_ptr))
                if hr_enum < 0 or not adapter_ptr.value:
                    break
                try:
                    adapter_vtable = _vtable_ptr(adapter_ptr)
                    get_desc1 = ctypes.WINFUNCTYPE(
                        ctypes.c_long,
                        ctypes.c_void_p,
                        ctypes.POINTER(DXGI_ADAPTER_DESC1),
                    )(adapter_vtable[10])
                    desc = DXGI_ADAPTER_DESC1()
                    if get_desc1(adapter_ptr, ctypes.byref(desc)) < 0:
                        idx += 1
                        continue

                    name = str(desc.Description).strip()
                    vendor_id = int(desc.VendorId)
                    flags = int(desc.Flags)
                    is_sw = _is_software_adapter(name, vendor_id, flags)
                    dedicated_gb = float(desc.DedicatedVideoMemory) / gib
                    shared_gb = float(desc.SharedSystemMemory) / gib

                    budget_gb: float | None = None
                    usage_gb: float | None = None
                    query_interface = ctypes.WINFUNCTYPE(
                        ctypes.c_long,
                        ctypes.c_void_p,
                        ctypes.POINTER(GUID),
                        ctypes.POINTER(ctypes.c_void_p),
                    )(adapter_vtable[0])
                    adapter3_ptr = ctypes.c_void_p()
                    if query_interface(adapter_ptr, ctypes.byref(iid_adapter3), ctypes.byref(adapter3_ptr)) >= 0 and adapter3_ptr.value:
                        try:
                            a3_vtable = _vtable_ptr(adapter3_ptr)
                            query_vmi = ctypes.WINFUNCTYPE(
                                ctypes.c_long,
                                ctypes.c_void_p,
                                wintypes.UINT,
                                wintypes.UINT,
                                ctypes.POINTER(DXGI_QUERY_VIDEO_MEMORY_INFO),
                            )(a3_vtable[14])
                            mem_info = DXGI_QUERY_VIDEO_MEMORY_INFO()
                            if query_vmi(adapter3_ptr, 0, _DXGI_MEMORY_SEGMENT_GROUP_LOCAL, ctypes.byref(mem_info)) >= 0:
                                budget_gb = float(mem_info.Budget) / gib
                                usage_gb = float(mem_info.CurrentUsage) / gib
                        finally:
                            _release(adapter3_ptr)

                    # Integrated APUs (including Ryzen AI Max) expose small dedicated carveout
                    # plus large unified shared/budget memory.
                    if dedicated_gb >= 1.0:
                        total_gb = dedicated_gb
                    elif budget_gb is not None and budget_gb > dedicated_gb:
                        total_gb = budget_gb
                    else:
                        total_gb = max(dedicated_gb, shared_gb)

                    if budget_gb is not None and usage_gb is not None and budget_gb > 0.0:
                        free_gb = max(0.0, min(total_gb, budget_gb - usage_gb))
                    else:
                        free_gb = total_gb

                    adapters.append(
                        {
                            "adapter_index": idx,
                            "name": name,
                            "vendor_id": vendor_id,
                            "device_id": int(desc.DeviceId),
                            "vendor": vendor_from_pci_id(vendor_id, name),
                            "is_software": is_sw,
                            "dedicated_vram_gb": round(dedicated_gb, 2),
                            "shared_memory_gb": round(shared_gb, 2),
                            "total_gb": round(total_gb, 2),
                            "free_gb": round(free_gb, 2),
                        }
                    )
                finally:
                    _release(adapter_ptr)
                idx += 1
        finally:
            _release(factory_ptr)
        return adapters
    except Exception:
        return []


def query_windows_amd_driver_info() -> dict[str, str | None]:
    """Read installed AMD Adrenalin / display driver version from Windows registry."""
    if not is_windows():
        return {"adrenalin_version": None, "driver_version": None}
    try:
        import winreg

        class_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        best_adrenalin: str | None = None
        best_driver: str | None = None
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, class_path) as class_key:
            sub_idx = 0
            while sub_idx < 64:
                try:
                    sub_name = winreg.EnumKey(class_key, sub_idx)
                except OSError:
                    break
                sub_idx += 1
                if not sub_name.isdigit():
                    continue
                try:
                    with winreg.OpenKey(class_key, sub_name) as dev_key:
                        def _reg_str(val_name: str) -> str:
                            try:
                                val, _ = winreg.QueryValueEx(dev_key, val_name)
                                return str(val or "").strip()
                            except OSError:
                                return ""

                        provider = _reg_str("ProviderName")
                        desc = _reg_str("DriverDesc")
                        match_id = _reg_str("MatchingDeviceId")
                        is_amd = (
                            "ven_1002" in match_id.lower()
                            or "amd" in provider.lower()
                            or "advanced micro devices" in provider.lower()
                            or "radeon" in desc.lower()
                        )
                        if not is_amd:
                            continue
                        adrenalin = _reg_str("RadeonSoftwareVersion") or _reg_str("Catalyst_Version")
                        drv = _reg_str("DriverVersion")
                        if adrenalin:
                            cur_v = parse_version_tuple(adrenalin)
                            best_v = parse_version_tuple(best_adrenalin)
                            if best_v is None or (cur_v is not None and cur_v > best_v):
                                best_adrenalin = adrenalin
                        if drv and not best_driver:
                            best_driver = drv
                except OSError:
                    continue
        return {
            "adrenalin_version": best_adrenalin,
            "driver_version": best_driver,
        }
    except Exception:
        return {"adrenalin_version": None, "driver_version": None}


def _select_best_hardware_adapter(adapters: list[dict[str, Any]]) -> dict[str, Any] | None:
    hardware = [a for a in adapters if not a.get("is_software")]
    if not hardware:
        return None

    def _score(entry: dict[str, Any]) -> tuple[int, int, float]:
        vendor = str(entry.get("vendor") or "other")
        name = str(entry.get("name") or "")
        dedicated = float(entry.get("dedicated_vram_gb") or 0.0)
        total = float(entry.get("total_gb") or 0.0)
        if vendor == "nvidia":
            tier = 4
        elif vendor == "amd" and is_amd_gpu_rocm_windows_supported(name):
            tier = 3
        elif vendor == "amd":
            tier = 2
        elif vendor == "intel":
            tier = 1
        else:
            tier = 0
        is_discrete = 1 if dedicated >= 2.0 else 0
        return (tier, is_discrete, total)

    return max(hardware, key=_score)


def has_hardware_directml_adapter() -> bool:
    """Return True on Windows when at least one non-software DXGI GPU adapter exists."""
    if not is_windows():
        return False
    adapters = query_windows_dxgi_adapters()
    if not adapters:
        # If DXGI could not be queried at all, avoid silently disabling explicit DML installs.
        return True
    return any(not a.get("is_software") for a in adapters)


def preferred_directml_device_id() -> int | None:
    """Return the DXGI adapter ordinal of the strongest hardware GPU for DirectML."""
    if not is_windows():
        return None
    best = _select_best_hardware_adapter(query_windows_dxgi_adapters())
    if best is None:
        return None
    raw_idx = best.get("adapter_index")
    return int(raw_idx) if raw_idx is not None else None


def query_linux_rocm_gpu() -> dict[str, Any] | None:
    """Best-effort AMD ROCm GPU probe on Linux without importing torch."""
    if is_windows() or sys.platform != "linux":
        return None
    if not Path("/dev/kfd").exists():
        return None
    executable = shutil.which("rocm-smi") or shutil.which("amd-smi")
    name = "AMD ROCm GPU"
    total_gb: float | None = None
    free_gb: float | None = None
    if executable and Path(executable).name == "rocm-smi":
        try:
            proc = subprocess.run(
                [executable, "--showproductname", "--showmeminfo", "vram"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
                **subprocess_no_window_kwargs(),
            )
            out = proc.stdout or ""
            prod_match = re.search(r"Card\s+(?:series|model)\s*:\s*(.+)", out, re.IGNORECASE)
            if prod_match:
                name = prod_match.group(1).strip()
            tot_match = re.search(r"VRAM Total Memory \(B\)\s*:\s*(\d+)", out)
            used_match = re.search(r"VRAM Total Used Memory \(B\)\s*:\s*(\d+)", out)
            if tot_match:
                total_gb = round(int(tot_match.group(1)) / float(1024**3), 2)
                if used_match:
                    used_gb = int(used_match.group(1)) / float(1024**3)
                    free_gb = round(max(0.0, total_gb - used_gb), 2)
                else:
                    free_gb = total_gb
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return {
        "name": name,
        "vendor": "amd",
        "total_gb": total_gb,
        "free_gb": free_gb,
        "rocm_supported": True,
        "directml_supported": False,
        "compute_supported": True,
        "driver_version": None,
        "min_driver_version": None,
        "driver_ok": True,
        "adapter_index": 0,
    }


def detect_windows_non_nvidia_gpu() -> dict[str, Any] | None:
    """Detect the primary non-NVIDIA Windows hardware GPU (AMD / Intel) via DXGI."""
    if not is_windows():
        return None
    adapters = query_windows_dxgi_adapters()
    best = _select_best_hardware_adapter(adapters)
    if best is None or best.get("vendor") == "nvidia":
        return None
    vendor = str(best.get("vendor") or "other")
    name = str(best.get("name") or "")
    if vendor == "amd":
        rocm_supported = is_amd_gpu_rocm_windows_supported(name)
        drv_info = query_windows_amd_driver_info()
        adrenalin_ver = drv_info.get("adrenalin_version")
        driver_ver = adrenalin_ver or drv_info.get("driver_version")
        driver_ok = is_amd_driver_rocm_ready(adrenalin_ver) if rocm_supported else True
        return {
            "name": name,
            "vendor": "amd",
            "total_gb": best.get("total_gb"),
            "free_gb": best.get("free_gb"),
            "adapter_index": best.get("adapter_index"),
            "rocm_supported": rocm_supported,
            "directml_supported": True,
            "compute_supported": rocm_supported,
            "driver_version": driver_ver,
            "min_driver_version": AMD_WINDOWS_MIN_DRIVER if rocm_supported else None,
            "driver_ok": driver_ok,
            "driver_download_url": AMD_WINDOWS_DRIVER_URL_EN,
        }
    return {
        "name": name,
        "vendor": vendor,
        "total_gb": best.get("total_gb"),
        "free_gb": best.get("free_gb"),
        "adapter_index": best.get("adapter_index"),
        "rocm_supported": False,
        "directml_supported": True,
        "compute_supported": False,
        "driver_version": None,
        "min_driver_version": None,
        "driver_ok": True,
        "driver_download_url": None,
    }


def detect_primary_gpu() -> dict[str, Any] | None:
    """Detect the primary GPU across NVIDIA CUDA, Windows DXGI (AMD/Intel), and Linux ROCm."""
    from bdf_studio.engines.vram import query_cuda_visible_nvidia_gpu

    nvidia_gpu = query_cuda_visible_nvidia_gpu()
    if nvidia_gpu is not None:
        return {
            "name": str(nvidia_gpu["name"]),
            "vendor": "nvidia",
            "total_gb": round(float(nvidia_gpu["total_gb"]), 2),
            "free_gb": round(float(nvidia_gpu["free_gb"]), 2),
            "adapter_index": 0,
            "rocm_supported": False,
            "directml_supported": is_windows(),
            "compute_supported": True,
            "driver_version": None,
            "min_driver_version": None,
            "driver_ok": True,
            "driver_download_url": None,
        }
    if is_windows():
        if find_nvidia_smi() is not None and os.environ.get("CUDA_VISIBLE_DEVICES") == "":
            # Respect explicit CUDA_VISIBLE_DEVICES="" masking in tests/CI.
            return None
        return detect_windows_non_nvidia_gpu()
    return query_linux_rocm_gpu()


def is_torch_rocm_runtime() -> bool:
    """Return True when the imported PyTorch module is built with AMD ROCm/HIP."""
    loaded = sys.modules.get("torch")
    if loaded is None:
        return False
    return bool(getattr(getattr(loaded, "version", None), "hip", None))


def apply_rocm_subprocess_env(env: dict[str, str]) -> dict[str, str]:
    """Ensure AMD ROCm runtime safeguards are present for engine child processes.

    ``MIOPEN_FIND_MODE=FAST`` avoids multi-minute exhaustive convolution kernel
    benchmarking on first VAE/vocoder decode under MIOpen and is ignored by NVIDIA.
    On Windows non-NVIDIA/ROCm environments, also pin eager compile and PyTorch LM
    backends so upstream Triton / nano-vllm paths do not crash.
    """
    env.setdefault("MIOPEN_FIND_MODE", "FAST")
    if is_windows() and find_nvidia_smi() is None:
        env.setdefault("TORCH_COMPILE_BACKEND", "eager")
        env.setdefault("ACESTEP_LM_BACKEND", "pt")
        env.setdefault("TOKENIZERS_PARALLELISM", "false")
    return env


def ensure_windows_rocm_distributed_shim() -> bool:
    """Install a minimal torch.distributed shim on Windows ROCm when omitted by wheels.

    AMD ROCm Windows PyTorch builds may omit full distributed collectives (``torch.distributed.nn``),
    causing ``vector_quantize_pytorch`` (imported by ACE-Step) to fail on import even during
    single-GPU inference. Returns True if a shim was applied.
    """
    if not is_windows():
        return False
    try:
        import types

        import torch  # type: ignore

        if not getattr(getattr(torch, "version", None), "hip", None):
            return False
        try:
            import torch.distributed as dist  # type: ignore
            from torch.distributed import nn as _dist_nn  # noqa: F401
            if hasattr(dist, "is_initialized") and hasattr(dist, "get_world_size"):
                return False
        except Exception:
            pass

        dist_mod = sys.modules.get("torch.distributed")
        if dist_mod is None:
            dist_mod = types.ModuleType("torch.distributed")
            sys.modules["torch.distributed"] = dist_mod
            torch.distributed = dist_mod  # type: ignore[attr-defined]
        if not hasattr(dist_mod, "is_available"):
            dist_mod.is_available = lambda: False  # type: ignore[attr-defined]
        if not hasattr(dist_mod, "is_initialized"):
            dist_mod.is_initialized = lambda: False  # type: ignore[attr-defined]
        if not hasattr(dist_mod, "get_world_size"):
            dist_mod.get_world_size = lambda group=None: 1  # type: ignore[attr-defined]
        if not hasattr(dist_mod, "get_rank"):
            dist_mod.get_rank = lambda group=None: 0  # type: ignore[attr-defined]
        if not hasattr(dist_mod, "all_reduce"):
            dist_mod.all_reduce = lambda tensor, *args, **kwargs: None  # type: ignore[attr-defined]
        if not hasattr(dist_mod, "broadcast"):
            dist_mod.broadcast = lambda tensor, *args, **kwargs: None  # type: ignore[attr-defined]
        if "torch.distributed.nn" not in sys.modules:
            nn_mod = types.ModuleType("torch.distributed.nn")
            nn_mod.all_gather = lambda tensor, *args, **kwargs: [tensor]  # type: ignore[attr-defined]
            nn_mod.all_reduce = lambda tensor, *args, **kwargs: tensor  # type: ignore[attr-defined]
            sys.modules["torch.distributed.nn"] = nn_mod
            dist_mod.nn = nn_mod  # type: ignore[attr-defined]
        return True
    except Exception:
        return False

