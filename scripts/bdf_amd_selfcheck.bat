@echo off
setlocal EnableExtensions DisableDelayedExpansion

set "NO_PAUSE=0"
set "FORCE_DEV=0"
set "CUSTOM_DIR="
set "BDF_BAT_SELF=%~f0"

call :parse_flags %*

if not "%~1"=="" call :check_first_arg "%~1"

set "INSTALL_DIR="
set "PY_EXE="
set "APP_ROOT="
set "FFMPEG_BIN="
set "RUN_MODE="

if "%FORCE_DEV%"=="1" goto :try_dev_fallback

if defined CUSTOM_DIR call :try_installed "%CUSTOM_DIR%"
if defined PY_EXE goto :runtime_found

call :try_installed "%~dp0."
if defined PY_EXE goto :runtime_found

if defined LOCALAPPDATA call :try_installed "%LOCALAPPDATA%\BDF Studio"
if defined PY_EXE goto :runtime_found
if defined LOCALAPPDATA call :try_installed "%LOCALAPPDATA%\Programs\BDF Studio"
if defined PY_EXE goto :runtime_found

if defined ProgramFiles call :try_installed "%ProgramFiles%\BDF Studio"
if defined PY_EXE goto :runtime_found

if defined ProgramFiles(x86) call :try_installed "%ProgramFiles(x86)%\BDF Studio"
if defined PY_EXE goto :runtime_found

call :try_registry_install
if defined PY_EXE goto :runtime_found

:try_dev_fallback
if not exist "%~dp0..\.venv\Scripts\python.exe" goto :not_found
if not exist "%~dp0..\bdf_studio\server\app.py" goto :not_found
for %%I in ("%~dp0..") do set "INSTALL_DIR=%%~fI"
for %%I in ("%~dp0..\.venv\Scripts\python.exe") do set "PY_EXE=%%~fI"
for %%I in ("%~dp0..") do set "APP_ROOT=%%~fI"
set "RUN_MODE=dev"
goto :runtime_found

:not_found
echo ============================================================================
echo  BDF Studio Windows AMD/DirectML Self-Check
echo ============================================================================
echo.
echo [ERROR] Installed BDF Studio runtime was not found.
echo Please run BDFStudio-Setup-x64.exe first, then double-click this script.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$raw = [IO.File]::ReadAllText($env:BDF_BAT_SELF, [Text.UTF8Encoding]::new($false)); $m1 = '# ===BDF_' + 'NOTFOUND_PS1_BEGIN==='; $m2 = '# ===BDF_' + 'NOTFOUND_PS1_END==='; $s = $raw.Split(@($m1), [StringSplitOptions]::None)[1].Split(@($m2), [StringSplitOptions]::None)[0]; Invoke-Expression $s" 2>nul
if "%NO_PAUSE%"=="0" pause
exit /b 2

:parse_flags
if "%~1"=="" exit /b 0
if /I "%~1"=="--no-pause" set "NO_PAUSE=1"
if /I "%~1"=="--dev" set "FORCE_DEV=1"
shift
goto :parse_flags

:check_first_arg
if exist "%~1\resources\runtime\python\python.exe" set "CUSTOM_DIR=%~1"
if defined CUSTOM_DIR exit /b 0
if /I "%~nx1"=="bdf-studio.exe" if exist "%~dp1resources\runtime\python\python.exe" set "CUSTOM_DIR=%~dp1"
if /I "%~nx1"=="BDF Studio.exe" if exist "%~dp1resources\runtime\python\python.exe" set "CUSTOM_DIR=%~dp1"
exit /b 0

:try_installed
set "CAND=%~f1"
if not defined CAND exit /b 0
if exist "%CAND%\resources\runtime\python\python.exe" if exist "%CAND%\resources\runtime\app\bdf_studio\server\app.py" goto :hit_res_runtime
if exist "%CAND%\runtime\python\python.exe" if exist "%CAND%\runtime\app\bdf_studio\server\app.py" goto :hit_flat_runtime
exit /b 0

:hit_res_runtime
set "INSTALL_DIR=%CAND%"
set "PY_EXE=%CAND%\resources\runtime\python\python.exe"
set "APP_ROOT=%CAND%\resources\runtime\app"
if exist "%CAND%\resources\runtime\ffmpeg\bin\ffmpeg.exe" set "FFMPEG_BIN=%CAND%\resources\runtime\ffmpeg\bin"
set "RUN_MODE=installed"
exit /b 0

:hit_flat_runtime
set "INSTALL_DIR=%CAND%"
set "PY_EXE=%CAND%\runtime\python\python.exe"
set "APP_ROOT=%CAND%\runtime\app"
if exist "%CAND%\runtime\ffmpeg\bin\ffmpeg.exe" set "FFMPEG_BIN=%CAND%\runtime\ffmpeg\bin"
set "RUN_MODE=installed"
exit /b 0

:try_registry_install
for /f "tokens=2,*" %%A in ('reg query "HKCU\Software\bdf\BDF Studio" /ve 2^>nul') do if not defined PY_EXE call :try_installed "%%B"
if defined PY_EXE exit /b 0
for /f "tokens=2,*" %%A in ('reg query "HKLM\Software\bdf\BDF Studio" /ve 2^>nul') do if not defined PY_EXE call :try_installed "%%B"
if defined PY_EXE exit /b 0
for /f "tokens=2,*" %%A in ('reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\BDF Studio" /v InstallLocation 2^>nul') do if not defined PY_EXE call :try_installed "%%B"
if defined PY_EXE exit /b 0
for /f "tokens=2,*" %%A in ('reg query "HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\BDF Studio" /v InstallLocation 2^>nul') do if not defined PY_EXE call :try_installed "%%B"
if defined PY_EXE exit /b 0
set "BDF_REG_TMP=%TEMP%\bdf_selfcheck_reg_%RANDOM%.txt"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$raw = [IO.File]::ReadAllText($env:BDF_BAT_SELF, [Text.UTF8Encoding]::new($false)); $m1 = '# ===BDF_' + 'FIND_INSTALL_PS1_BEGIN==='; $m2 = '# ===BDF_' + 'FIND_INSTALL_PS1_END==='; $s = $raw.Split(@($m1), [StringSplitOptions]::None)[1].Split(@($m2), [StringSplitOptions]::None)[0]; Invoke-Expression $s" > "%BDF_REG_TMP%" 2>nul
if exist "%BDF_REG_TMP%" (
    for /f "usebackq delims=" %%D in ("%BDF_REG_TMP%") do if not defined PY_EXE call :try_installed "%%~D"
    del /f /q "%BDF_REG_TMP%" >nul 2>nul
)
exit /b 0

:runtime_found
set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONUNBUFFERED=1"
set "PYTHONPATH=%APP_ROOT%"
set "BDF_SELFCHECK_MODE=%RUN_MODE%"
set "BDF_SELFCHECK_INSTALL_DIR=%INSTALL_DIR%"
set "BDF_SELFCHECK_APP_ROOT=%APP_ROOT%"
set "BDF_SELFCHECK_PY_EXE=%PY_EXE%"
set "BDF_SELFCHECK_FFMPEG_BIN=%FFMPEG_BIN%"
if defined FFMPEG_BIN set "PATH=%FFMPEG_BIN%;%PATH%"

"%PY_EXE%" -I -X utf8 -c "import os, pathlib, sys; sys.path.insert(0, os.environ['BDF_SELFCHECK_APP_ROOT']); p = pathlib.Path(sys.argv[1]); marker = '# ===BDF_' + 'SELFCHECK_PY_BEGIN==='; code = p.read_text(encoding='utf-8').split(marker, 1)[1]; sys.argv = [str(p)] + sys.argv[2:]; exec(compile(code, str(p), 'exec'), {'__name__': '__main__', '__file__': str(p)})" "%~f0" %*
set "RC=%ERRORLEVEL%"

echo.
if "%NO_PAUSE%"=="0" pause
exit /b %RC%

# ===BDF_FIND_INSTALL_PS1_BEGIN===
$paths = @(
    'HKCU:\Software\bdf\BDF Studio',
    'HKLM:\Software\bdf\BDF Studio',
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
foreach ($p in $paths) {
    Get-ItemProperty -Path $p -ErrorAction SilentlyContinue | ForEach-Object {
        $hit = ($_.PSPath -match 'BDF Studio') -or ($_.DisplayName -and $_.DisplayName -match 'BDF Studio')
        if ($hit) {
            foreach ($v in @($_.InstallLocation, $_.'(default)', $_.UninstallString, $_.DisplayIcon)) {
                if ($v) {
                    $s = ($v -replace '"', '').Trim()
                    if ($s -match '\.exe') {
                        $s = Split-Path -Parent ($s -replace ',.*$', '')
                    }
                    if ($s -and (Test-Path (Join-Path $s 'resources\runtime\python\python.exe'))) {
                        Write-Output $s
                        exit 0
                    }
                }
            }
        }
    }
}
# ===BDF_FIND_INSTALL_PS1_END===

# ===BDF_NOTFOUND_PS1_BEGIN===
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Write-Host '未检测到已安装的 BDF Studio！' -ForegroundColor Red
Write-Host '请先双击运行 BDFStudio-Setup-x64.exe 完成安装，然后再重新双击本脚本。'
Write-Host '如果你安装在了自定义目录，可以把 BDF Studio 安装文件夹直接拖到本脚本图标上运行。'
$desktop = [Environment]::GetFolderPath('Desktop')
if (-not $desktop) { $desktop = $env:USERPROFILE }
$out = Join-Path $desktop 'BDF_Studio_AMD_SelfCheck_NotInstalled.txt'
$gpus = Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | ForEach-Object { "$($_.Name) | Driver=$($_.DriverVersion) | AdapterRAM=$($_.AdapterRAM)" }
$os = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue
$lines = @('BDF Studio AMD Self-Check: Not Installed', ('Time: ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')), ('OS: ' + $os.Caption + ' ' + $os.Version + ' Build ' + $os.BuildNumber), 'GPUs:') + $gpus
[IO.File]::WriteAllLines($out, $lines, [System.Text.UTF8Encoding]::new($true))
Write-Host ('已将基础硬件信息保存到: ' + $out)
# ===BDF_NOTFOUND_PS1_END===

# ===BDF_SELFCHECK_PY_BEGIN===
from __future__ import annotations

import argparse
import ctypes
import datetime
import gc
import importlib.metadata
import importlib.util
import json
import math
import os
import platform
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback
from ctypes import wintypes
from pathlib import Path
from typing import Any


def _configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _resolve_desktop_dir() -> Path:
    """Resolve the real Windows Desktop path (handles OneDrive redirection and CJK usernames)."""
    try:
        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        # FOLDERID_Desktop = {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
        folder_id = GUID(
            0xB4BFCC3A,
            0xDB2C,
            0x424C,
            (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41),
        )
        ptr = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(ptr))
        if hr == 0 and ptr.value:
            val = Path(ptr.value)
            ole32.CoTaskMemFree(ptr)
            if val.is_dir():
                return val
    except Exception:
        pass

    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            raw, _ = winreg.QueryValueEx(key, "Desktop")
            expanded = Path(os.path.expandvars(str(raw)))
            if expanded.is_dir():
                return expanded
    except Exception:
        pass

    for fallback in (Path.home() / "Desktop", Path.home(), Path(tempfile.gettempdir())):
        if fallback.is_dir():
            return fallback
    return Path.cwd()


def _resolve_real_data_dir() -> Path:
    custom = (os.environ.get("BDF_STUDIO_DATA_DIR") or "").strip()
    if custom:
        return Path(custom).expanduser()
    local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app:
        return Path(local_app) / "studio.bdf.workstation" / "BDFStudioData"
    return Path.home() / "AppData" / "Local" / "studio.bdf.workstation" / "BDFStudioData"


def _dist_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except Exception:
        return None


def _query_windows_os_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "platform": platform.platform(),
        "release": platform.release(),
        "version": platform.version(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
    }
    try:
        wv = sys.getwindowsversion()
        info["win_major"] = wv.major
        info["win_minor"] = wv.minor
        info["win_build"] = wv.build
    except Exception:
        pass
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
        ) as key:
            for field in ("ProductName", "DisplayVersion", "ReleaseId", "CurrentBuild", "UBR"):
                try:
                    val, _ = winreg.QueryValueEx(key, field)
                    info[field] = val
                except OSError:
                    pass
    except Exception:
        pass
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            cpu_name, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            info["cpu_name"] = str(cpu_name).strip()
    except Exception:
        pass
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        mem = MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            gib = float(1024**3)
            info["ram_total_gb"] = round(mem.ullTotalPhys / gib, 2)
            info["ram_avail_gb"] = round(mem.ullAvailPhys / gib, 2)
            info["commit_limit_gb"] = round(mem.ullTotalPageFile / gib, 2)
            info["commit_avail_gb"] = round(mem.ullAvailPageFile / gib, 2)
    except Exception:
        pass
    return info


def _query_webview2_version() -> str | None:
    try:
        import winreg

        guid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
        candidates = [
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{guid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{guid}"),
            (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{guid}"),
        ]
        for hive, subkey in candidates:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    pv, _ = winreg.QueryValueEx(key, "pv")
                    text = str(pv or "").strip()
                    if text and text != "0.0.0.0":
                        return text
            except OSError:
                continue
    except Exception:
        pass
    return None


def _query_display_driver_registry() -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    try:
        import winreg

        class_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        fields = (
            "DriverDesc",
            "ProviderName",
            "DriverVersion",
            "DriverDate",
            "RadeonSoftwareVersion",
            "Catalyst_Version",
            "ReleaseVersion",
            "MatchingDeviceId",
        )
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, class_path) as class_key:
            idx = 0
            while idx < 64:
                try:
                    sub = winreg.EnumKey(class_key, idx)
                except OSError:
                    break
                idx += 1
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(class_key, sub) as dev_key:
                        row: dict[str, str] = {"slot": sub}
                        for name in fields:
                            try:
                                val, _ = winreg.QueryValueEx(dev_key, name)
                                s = str(val or "").strip()
                                if s:
                                    row[name] = s
                            except OSError:
                                pass
                        if len(row) > 1:
                            entries.append(row)
                except OSError:
                    continue
    except Exception:
        pass
    return entries


# ---------------------------------------------------------------------------
# Pure-Python minimal ONNX protobuf builder (zero external `onnx` package dep)
# ---------------------------------------------------------------------------
def _pb_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _pb_key(field_no: int, wire_type: int) -> bytes:
    return _pb_varint((field_no << 3) | wire_type)


def _pb_int(field_no: int, value: int) -> bytes:
    return _pb_key(field_no, 0) + _pb_varint(value)


def _pb_float(field_no: int, value: float) -> bytes:
    return _pb_key(field_no, 5) + struct.pack("<f", float(value))


def _pb_bytes(field_no: int, data: bytes) -> bytes:
    return _pb_key(field_no, 2) + _pb_varint(len(data)) + data


def _pb_str(field_no: int, text: str) -> bytes:
    return _pb_bytes(field_no, text.encode("utf-8"))


def _pb_attr_ints(name: str, values: list[int]) -> bytes:
    buf = _pb_str(1, name)
    for v in values:
        buf += _pb_int(8, v)  # AttributeProto.ints = field 8
    buf += _pb_int(20, 7)  # AttributeType.INTS = 7
    return buf


def _pb_attr_float(name: str, value: float) -> bytes:
    return _pb_str(1, name) + _pb_float(2, value) + _pb_int(20, 1)  # FLOAT


def _pb_attr_int(name: str, value: int) -> bytes:
    return _pb_str(1, name) + _pb_int(3, value) + _pb_int(20, 2)  # INT


def _pb_tensor_f32(name: str, arr: Any) -> bytes:
    import numpy as np

    a = np.ascontiguousarray(arr, dtype=np.float32)
    buf = bytearray()
    for d in a.shape:
        buf += _pb_int(1, int(d))
    buf += _pb_int(2, 1)  # FLOAT
    buf += _pb_str(8, name)
    buf += _pb_bytes(9, a.tobytes())
    return bytes(buf)


def _pb_value_info_f32(name: str, dims: list[int | str]) -> bytes:
    shape_buf = bytearray()
    for d in dims:
        if isinstance(d, int):
            dim_msg = _pb_int(1, d)
        else:
            dim_msg = _pb_str(2, str(d))
        shape_buf += _pb_bytes(1, dim_msg)
    tensor_type = _pb_int(1, 1) + _pb_bytes(2, bytes(shape_buf))
    type_proto = _pb_bytes(1, tensor_type)
    return _pb_str(1, name) + _pb_bytes(2, type_proto)


def _pb_node(
    op_type: str,
    inputs: list[str],
    outputs: list[str],
    name: str,
    attrs: list[bytes] | None = None,
) -> bytes:
    buf = bytearray()
    for i in inputs:
        buf += _pb_str(1, i)
    for o in outputs:
        buf += _pb_str(2, o)
    buf += _pb_str(3, name)
    buf += _pb_str(4, op_type)
    for a in (attrs or []):
        buf += _pb_bytes(5, a)
    return bytes(buf)


def _build_diffsinger_like_onnx() -> bytes:
    """Build a synthetic ONNX graph mimicking DiffSinger WaveNet + NSF-HiFiGAN + Attention ops.

    Operators covered:
    - 3 stacked 1D dilated WaveNet residual blocks (192 -> 384 -> 192, dilations 1/2/4)
    - Sigmoid/Tanh gated activation + residual Add
    - Sin + Mul (NSF harmonic source modulation)
    - Transpose + MatMul + Softmax (Transformer projection branch)
    - ConvTranspose 1D upsampling (192 -> 64, stride=2) + LeakyRelu + output Conv (64 -> 1)
    - Dynamic time axis ``T`` to exercise variable-length phrase execution under DirectML.
    """
    import numpy as np

    rng = np.random.default_rng(20270102)
    ch = 192
    hidden = 384
    nodes: list[bytes] = []
    inits: list[bytes] = []

    cur = "x"
    for blk, dil in enumerate((1, 2, 4)):
        w_dil = (rng.standard_normal((hidden, ch, 3)) * 0.04).astype(np.float32)
        b_dil = (rng.standard_normal((hidden,)) * 0.01).astype(np.float32)
        w_proj = (rng.standard_normal((ch, hidden, 1)) * 0.04).astype(np.float32)
        b_proj = np.zeros((ch,), dtype=np.float32)
        wd_n, bd_n = f"w_dil_{blk}", f"b_dil_{blk}"
        wp_n, bp_n = f"w_proj_{blk}", f"b_proj_{blk}"
        inits.extend([
            _pb_tensor_f32(wd_n, w_dil),
            _pb_tensor_f32(bd_n, b_dil),
            _pb_tensor_f32(wp_n, w_proj),
            _pb_tensor_f32(bp_n, b_proj),
        ])
        h_c, h_s, h_t, h_g, h_p, h_r = (
            f"hc_{blk}", f"hs_{blk}", f"ht_{blk}", f"hg_{blk}", f"hp_{blk}", f"hr_{blk}"
        )
        nodes.extend([
            _pb_node(
                "Conv",
                [cur, wd_n, bd_n],
                [h_c],
                f"wavenet_dilated_conv_{blk}",
                [
                    _pb_attr_ints("dilations", [dil]),
                    _pb_attr_ints("kernel_shape", [3]),
                    _pb_attr_ints("pads", [dil, dil]),
                    _pb_attr_ints("strides", [1]),
                ],
            ),
            _pb_node("Sigmoid", [h_c], [h_s], f"gate_sig_{blk}"),
            _pb_node("Tanh", [h_c], [h_t], f"gate_tanh_{blk}"),
            _pb_node("Mul", [h_s, h_t], [h_g], f"gate_mul_{blk}"),
            _pb_node(
                "Conv",
                [h_g, wp_n, bp_n],
                [h_p],
                f"wavenet_proj_{blk}",
                [
                    _pb_attr_ints("kernel_shape", [1]),
                    _pb_attr_ints("pads", [0, 0]),
                    _pb_attr_ints("strides", [1]),
                ],
            ),
            _pb_node("Add", [cur, h_p], [h_r], f"residual_add_{blk}"),
        ])
        cur = h_r

    w_attn = (rng.standard_normal((ch, ch)) * 0.05).astype(np.float32)
    w_up = (rng.standard_normal((ch, 64, 4)) * 0.05).astype(np.float32)
    b_up = np.zeros((64,), dtype=np.float32)
    w_out = (rng.standard_normal((1, 64, 3)) * 0.05).astype(np.float32)
    b_out = np.zeros((1,), dtype=np.float32)
    inits.extend([
        _pb_tensor_f32("w_attn", w_attn),
        _pb_tensor_f32("w_up", w_up),
        _pb_tensor_f32("b_up", b_up),
        _pb_tensor_f32("w_out", w_out),
        _pb_tensor_f32("b_out", b_out),
    ])

    nodes.extend([
        _pb_node("Sin", [cur], ["h_sin"], "nsf_harmonic_sin"),
        _pb_node("Mul", [cur, "h_sin"], ["h_mod"], "nsf_mod"),
        _pb_node("Add", [cur, "h_mod"], ["h_feat"], "nsf_mix"),
        _pb_node("Transpose", ["h_feat"], ["h_t"], "attn_t1", [_pb_attr_ints("perm", [0, 2, 1])]),
        _pb_node("MatMul", ["h_t", "w_attn"], ["h_mm"], "attn_matmul"),
        _pb_node("Softmax", ["h_mm"], ["h_sm"], "attn_softmax", [_pb_attr_int("axis", -1)]),
        _pb_node("Transpose", ["h_sm"], ["h_att_c"], "attn_t2", [_pb_attr_ints("perm", [0, 2, 1])]),
        _pb_node("Add", ["h_feat", "h_att_c"], ["h_pre_up"], "attn_skip"),
        _pb_node(
            "ConvTranspose",
            ["h_pre_up", "w_up", "b_up"],
            ["h_up"],
            "vocoder_up",
            [
                _pb_attr_ints("kernel_shape", [4]),
                _pb_attr_ints("pads", [1, 1]),
                _pb_attr_ints("strides", [2]),
            ],
        ),
        _pb_node("LeakyRelu", ["h_up"], ["h_lrelu"], "vocoder_lrelu", [_pb_attr_float("alpha", 0.1)]),
        _pb_node(
            "Conv",
            ["h_lrelu", "w_out", "b_out"],
            ["y"],
            "vocoder_out",
            [
                _pb_attr_ints("kernel_shape", [3]),
                _pb_attr_ints("pads", [1, 1]),
                _pb_attr_ints("strides", [1]),
            ],
        ),
    ])

    graph = bytearray()
    for n in nodes:
        graph += _pb_bytes(1, n)
    graph += _pb_str(2, "bdf_diffsinger_synthetic_graph")
    for t in inits:
        graph += _pb_bytes(5, t)
    graph += _pb_bytes(11, _pb_value_info_f32("x", [1, ch, "T"]))
    graph += _pb_bytes(12, _pb_value_info_f32("y", [1, 1, "T2"]))

    opset = _pb_int(2, 13)
    model = _pb_int(1, 8) + _pb_bytes(7, bytes(graph)) + _pb_bytes(8, opset)
    return model


def _build_tiny_acoustic_onnx() -> bytes:
    """Second small synthetic ONNX model to test multi-session DirectML coexistence."""
    import numpy as np

    rng = np.random.default_rng(20270103)
    w1 = (rng.standard_normal((192, 192, 3)) * 0.05).astype(np.float32)
    b1 = np.zeros((192,), dtype=np.float32)
    nodes = [
        _pb_node(
            "Conv",
            ["x", "w1", "b1"],
            ["h"],
            "conv1",
            [
                _pb_attr_ints("kernel_shape", [3]),
                _pb_attr_ints("pads", [1, 1]),
                _pb_attr_ints("strides", [1]),
            ],
        ),
        _pb_node("Tanh", ["h"], ["y"], "act"),
    ]
    graph = bytearray()
    for n in nodes:
        graph += _pb_bytes(1, n)
    graph += _pb_str(2, "bdf_secondary_session_graph")
    graph += _pb_bytes(5, _pb_tensor_f32("w1", w1))
    graph += _pb_bytes(5, _pb_tensor_f32("b1", b1))
    graph += _pb_bytes(11, _pb_value_info_f32("x", [1, 192, "T"]))
    graph += _pb_bytes(12, _pb_value_info_f32("y", [1, 192, "T"]))
    opset = _pb_int(2, 13)
    return _pb_int(1, 8) + _pb_bytes(7, bytes(graph)) + _pb_bytes(8, opset)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=4)
        except Exception:
            pass


def _tail_file_safe(path: Path, max_lines: int = 60) -> dict[str, Any]:
    out: dict[str, Any] = {"path": str(path), "exists": path.is_file(), "size_bytes": 0, "lines": []}
    if not path.is_file():
        return out
    try:
        out["size_bytes"] = path.stat().st_size
        with path.open("rb") as f:
            size = out["size_bytes"]
            read_bytes = min(size, 64 * 1024)
            f.seek(max(0, size - read_bytes))
            raw = f.read(read_bytes)
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()[-max_lines:]
        out["lines"] = lines
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


class SelfCheckRunner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.mode = os.environ.get("BDF_SELFCHECK_MODE", "unknown")
        self.install_dir = Path(os.environ.get("BDF_SELFCHECK_INSTALL_DIR") or ".").resolve()
        self.app_root = Path(os.environ.get("BDF_SELFCHECK_APP_ROOT") or ".").resolve()
        self.py_exe = Path(os.environ.get("BDF_SELFCHECK_PY_EXE") or sys.executable).resolve()
        raw_ff = (os.environ.get("BDF_SELFCHECK_FFMPEG_BIN") or "").strip()
        self.ffmpeg_bin = Path(raw_ff).resolve() if raw_ff else None
        self.real_data_dir = _resolve_real_data_dir()
        self.started_at = datetime.datetime.now()
        self.checks: list[dict[str, Any]] = []
        self.details: dict[str, Any] = {}
        self.summary_facts: dict[str, str] = {}

    def record(self, key: str, title: str, status: str, summary: str, data: Any = None) -> None:
        # status: PASS | WARN | FAIL | SKIP | INFO
        self.checks.append(
            {
                "key": key,
                "title": title,
                "status": status,
                "summary": summary,
            }
        )
        if data is not None:
            self.details[key] = data
        tag = f"[{status:<4}]"
        print(f"  {tag} {title}: {summary}", flush=True)

    def _run_phase(self, step_idx: int, total_steps: int, label: str, fn) -> None:
        print(f"\n[{step_idx}/{total_steps}] {label}...", flush=True)
        try:
            fn()
        except Exception as exc:
            tb = traceback.format_exc()
            self.record(
                f"phase_{step_idx}_crash",
                label,
                "FAIL",
                f"未预期异常 ({type(exc).__name__}: {exc})",
                {"traceback": tb},
            )

    # ------------------------------------------------------------------
    # Phase 1: Install layout, Windows prerequisites, FFmpeg & packages
    # ------------------------------------------------------------------
    def phase_1_environment(self) -> None:
        os_info = _query_windows_os_info()
        exe_candidates = [
            self.install_dir / "BDF Studio.exe",
            self.install_dir / "bdf-studio.exe",
        ]
        found_exe = next((p for p in exe_candidates if p.is_file()), None)
        frontend_index = self.app_root / "frontend" / "dist" / "index.html"

        try:
            import bdf_studio

            app_version = getattr(bdf_studio, "__version__", "unknown")
        except Exception as exc:
            app_version = f"import_failed: {exc}"

        self.summary_facts["app_version"] = str(app_version)
        self.summary_facts["mode"] = self.mode
        raw_product = str(os_info.get("ProductName", "Windows") or "Windows")
        win_build = int(os_info.get("win_build") or 0)
        if win_build >= 22000 and raw_product.startswith("Windows 10"):
            raw_product = raw_product.replace("Windows 10", "Windows 11", 1)
        self.summary_facts["os"] = (
            f"{raw_product} "
            f"{os_info.get('DisplayVersion', '')} "
            f"(Build {os_info.get('win_build', os_info.get('CurrentBuild', '?'))})"
        ).strip()

        install_ok = self.py_exe.is_file() and (self.app_root / "bdf_studio" / "server" / "app.py").is_file()
        has_amd_module = (self.app_root / "bdf_studio" / "core" / "gpu_detection.py").is_file()
        self.has_amd_module = has_amd_module
        self.record(
            "install_layout",
            "安装目录与运行环境",
            "PASS" if (install_ok and has_amd_module) else "FAIL",
            (
                f"mode={self.mode}, version={app_version}, frontend_dist={'有' if frontend_index.is_file() else '缺失'}, AMD模块=已包含"
                if has_amd_module
                else f"mode={self.mode}, version={app_version} — 缺少 AMD/DirectML 模块（疑似安装了旧版安装包，请安装最新 CI 测试版 BDFStudio-Setup-x64.exe）"
            ),
            {
                "mode": self.mode,
                "app_version": app_version,
                "has_amd_gpu_detection_module": has_amd_module,
                "install_dir": str(self.install_dir),
                "desktop_exe": str(found_exe) if found_exe else None,
                "python_exe": str(self.py_exe),
                "app_root": str(self.app_root),
                "frontend_dist_exists": frontend_index.is_file(),
                "real_data_dir": str(self.real_data_dir),
                "os_info": os_info,
            },
        )

        # VC++ 2015-2022 & DirectX 12 DLLs
        sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        dll_checks: dict[str, Any] = {}
        for dll_name in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "dxgi.dll", "d3d12.dll"):
            dll_path = sys32 / dll_name
            loaded = False
            err = None
            try:
                ctypes.WinDLL(dll_name)
                loaded = True
            except OSError as exc:
                err = str(exc)
            dll_checks[dll_name] = {
                "exists_in_sys32": dll_path.is_file(),
                "loadable": loaded,
                "error": err,
            }

        ort_dml_dll = None
        try:
            import onnxruntime as ort  # type: ignore

            capi_dir = Path(ort.__file__).resolve().parent / "capi"
            cand = capi_dir / "DirectML.dll"
            if cand.is_file():
                ort_dml_dll = {"path": str(cand), "size_bytes": cand.stat().st_size}
        except Exception:
            pass

        wv2_ver = _query_webview2_version()
        vc_ok = dll_checks["vcruntime140_1.dll"]["loadable"] and dll_checks["d3d12.dll"]["loadable"]
        prereq_status = "PASS" if (vc_ok and wv2_ver) else ("WARN" if vc_ok else "FAIL")
        self.record(
            "windows_prereqs",
            "系统运行库 (VC++ / DirectX 12 / WebView2)",
            prereq_status,
            f"VC++={'正常' if dll_checks['vcruntime140_1.dll']['loadable'] else '缺失'}, "
            f"D3D12={'正常' if dll_checks['d3d12.dll']['loadable'] else '缺失'}, "
            f"WebView2={wv2_ver or '未检测到'}",
            {
                "dlls": dll_checks,
                "bundled_directml_dll": ort_dml_dll,
                "webview2_version": wv2_ver,
            },
        )

        # Bundled / PATH FFmpeg check + real rubberband execution
        ff_exe = (
            (self.ffmpeg_bin / "ffmpeg.exe")
            if (self.ffmpeg_bin and (self.ffmpeg_bin / "ffmpeg.exe").is_file())
            else (Path(shutil.which("ffmpeg")) if shutil.which("ffmpeg") else None)
        )
        if ff_exe is None or not ff_exe.is_file():
            self.record("ffmpeg", "内置 FFmpeg 音频引擎", "FAIL", "未找到 ffmpeg.exe", {"ffmpeg_path": None})
        else:
            ver_proc = subprocess.run(
                [str(ff_exe), "-version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=12,
                check=False,
            )
            flt_proc = subprocess.run(
                [str(ff_exe), "-hide_banner", "-filters"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=12,
                check=False,
            )
            has_rb = "rubberband" in (flt_proc.stdout or "")
            has_sub = "subtitles" in (flt_proc.stdout or "")
            smoke_proc = subprocess.run(
                [
                    str(ff_exe),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=0.25",
                    "-af",
                    "rubberband=pitch=1.05",
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=False,
            )
            ff_ok = (ver_proc.returncode == 0) and has_rb and has_sub and (smoke_proc.returncode == 0)
            first_ver = (ver_proc.stdout or "").splitlines()[0] if ver_proc.stdout else ""
            self.record(
                "ffmpeg",
                "内置 FFmpeg 与 rubberband 实测",
                "PASS" if ff_ok else "FAIL",
                f"rubberband={'支持' if has_rb else '缺失'}, subtitles={'支持' if has_sub else '缺失'}, 实测={'通过' if smoke_proc.returncode == 0 else '失败'}",
                {
                    "ffmpeg_path": str(ff_exe),
                    "version_line": first_ver,
                    "has_rubberband": has_rb,
                    "has_subtitles": has_sub,
                    "rubberband_smoke_rc": smoke_proc.returncode,
                    "rubberband_smoke_stderr": (smoke_proc.stderr or "").strip()[:500],
                },
            )

        # Python packages & ORT conflict check
        pkgs = {
            name: _dist_version(name)
            for name in (
                "onnxruntime",
                "onnxruntime-directml",
                "onnxruntime-gpu",
                "numpy",
                "scipy",
                "soundfile",
                "fastapi",
                "uvicorn",
                "httpx",
                "torch",
                "torchaudio",
            )
        }
        ort_dists = [k for k in ("onnxruntime", "onnxruntime-directml", "onnxruntime-gpu") if pkgs.get(k)]
        conflict = len(ort_dists) > 1
        if conflict:
            pkg_status = "FAIL"
            pkg_msg = f"检测到多个 onnxruntime 包冲突: {', '.join(ort_dists)}"
        elif self.mode == "installed" and not pkgs.get("onnxruntime-directml") and not pkgs.get("onnxruntime-gpu"):
            pkg_status = "FAIL"
            pkg_msg = f"安装包内未检测到 onnxruntime-directml (当前: {ort_dists})"
        else:
            pkg_status = "PASS"
            pkg_msg = f"ORT={', '.join(f'{k}=={pkgs[k]}' for k in ort_dists) or 'none'} (无包冲突)"
        self.record("python_packages", "Python 核心依赖与 ORT 包检查", pkg_status, pkg_msg, pkgs)

    # ------------------------------------------------------------------
    # Phase 2: DXGI GPU detection, AMD Adrenalin driver & VRAMManager
    # ------------------------------------------------------------------
    def phase_2_gpu_and_driver(self) -> None:
        if not getattr(self, "has_amd_module", True):
            self.record(
                "gpu_dxgi",
                "DXGI 显卡识别、显存与驱动版本",
                "FAIL",
                "当前安装的 BDF Studio 为旧版本，不包含 bdf_studio.core.gpu_detection，请先安装最新测试版安装包",
                {"display_driver_registry": _query_display_driver_registry()},
            )
            return

        from bdf_studio.core.gpu_detection import (
            AMD_WINDOWS_MIN_DRIVER,
            detect_primary_gpu,
            has_hardware_directml_adapter,
            is_amd_gpu_rocm_windows_supported,
            preferred_directml_device_id,
            query_windows_amd_driver_info,
            query_windows_dxgi_adapters,
        )
        from bdf_studio.engines.vram import VRAMManager

        adapters = query_windows_dxgi_adapters()
        amd_drv = query_windows_amd_driver_info()
        primary = detect_primary_gpu()
        hw_dml = has_hardware_directml_adapter()
        dml_id = preferred_directml_device_id()
        vm = VRAMManager()
        vram_status = vm.status(allow_cached=False)
        vram_avail = vm.available_gb()
        reg_drivers = _query_display_driver_registry()

        if primary:
            gpu_name = str(primary.get("name") or "Unknown")
            vendor = str(primary.get("vendor") or "unknown")
            total_gb = primary.get("total_gb")
            free_gb = primary.get("free_gb")
            drv_ver = primary.get("driver_version")
            rocm_sup = bool(primary.get("rocm_supported"))
            dml_sup = bool(primary.get("directml_supported"))
            self.summary_facts["gpu"] = f"{gpu_name} ({total_gb} GB, vendor={vendor})"
            self.summary_facts["driver"] = str(drv_ver or amd_drv.get("driver_version") or "N/A")
            self.summary_facts["dml_device_id"] = str(dml_id)

            # Verify preferred_directml_device_id actually points to a non-software adapter
            selected_adapter = next((a for a in adapters if a.get("adapter_index") == dml_id), None)
            selected_ok = selected_adapter is not None and not selected_adapter.get("is_software")

            if vendor == "amd":
                arch_note = (
                    f"ROCm 支持卡 (需驱动 >= {AMD_WINDOWS_MIN_DRIVER})"
                    if rocm_sup
                    else "DirectML 加速卡 (如 RX 6700 XT，不在官方 Windows ROCm 列表，属预期)"
                )
                status = "PASS" if (hw_dml and selected_ok and (total_gb or 0) >= 2.0) else "WARN"
                msg = (
                    f"{gpu_name} | 显存 {free_gb}/{total_gb} GB | DirectML device_id={dml_id} | "
                    f"驱动={drv_ver or '未知'} | {arch_note}"
                )
            else:
                status = "PASS" if (hw_dml and selected_ok) else "WARN"
                msg = f"{gpu_name} ({vendor}) | 显存 {free_gb}/{total_gb} GB | DirectML device_id={dml_id}"
        else:
            self.summary_facts["gpu"] = "未检测到独立/硬件 GPU"
            status = "FAIL"
            msg = f"detect_primary_gpu() 返回 None (DXGI 枚举到 {len(adapters)} 个适配器)"

        self.record(
            "gpu_dxgi",
            "DXGI 显卡识别、显存与驱动版本",
            status,
            msg,
            {
                "primary_gpu": primary,
                "dxgi_adapters": adapters,
                "amd_driver_info": amd_drv,
                "has_hardware_directml_adapter": hw_dml,
                "preferred_directml_device_id": dml_id,
                "rocm_matrix_check": is_amd_gpu_rocm_windows_supported(
                    str(primary.get("name") or "") if primary else ""
                ),
                "vram_manager_status": vram_status,
                "vram_manager_available_gb": vram_avail,
                "display_driver_registry": reg_drivers,
            },
        )

    # ------------------------------------------------------------------
    # Phase 3: Full collect_runtime_diagnostics() contract check
    # ------------------------------------------------------------------
    def phase_3_runtime_diagnostics(self) -> None:
        from bdf_studio.core.runtime_diagnostics import collect_runtime_diagnostics

        diag = collect_runtime_diagnostics(repo_root=self.app_root, data_dir=self.real_data_dir)
        gpu = diag.get("gpu") or {}
        ds = diag.get("diffsinger") or {}
        warnings = list(diag.get("warnings") or [])

        issues: list[str] = []
        if ds.get("onnxruntime_package_conflict"):
            issues.append("onnxruntime 存在包冲突")
        if gpu.get("vendor") == "amd":
            if ds.get("active_backend") != "directml":
                issues.append(f"AMD 显卡下 DiffSinger active_backend 应为 directml，实际为 {ds.get('active_backend')!r}")
            if not ds.get("onnxruntime_gpu_ready"):
                issues.append("AMD 显卡下 diffsinger.onnxruntime_gpu_ready 为 False")
            if not gpu.get("compute_supported"):
                # On DirectML-only AMD GPUs (e.g. RX 6700 XT), bootstrap_models.py warning must NOT nag the user
                for w in warnings:
                    if "bootstrap_models.py" in w or "CUDA" in w:
                        issues.append(f"DirectML-only A 卡出现了误导性警告: {w}")
        if (diag.get("ffmpeg") or {}).get("status") != "ok":
            issues.append(f"ffmpeg 状态异常: {(diag.get('ffmpeg') or {}).get('detail')}")

        status = "PASS" if not issues else "FAIL"
        summary = (
            f"vendor={gpu.get('vendor')}, backend={gpu.get('backend')}, "
            f"diffsinger_backend={ds.get('active_backend')}, warnings={len(warnings)}"
            + (f" | 问题: {'; '.join(issues)}" if issues else "")
        )
        self.record("runtime_diagnostics", "系统诊断接口数据契约检查", status, summary, diag)

    # ------------------------------------------------------------------
    # Phase 4: Real DirectML (or CUDA) ONNX inference & numerical parity
    # ------------------------------------------------------------------
    def phase_4_onnx_gpu_inference(self) -> None:
        import numpy as np
        import onnxruntime as ort  # type: ignore

        available = list(ort.get_available_providers())
        dml_id = None
        if getattr(self, "has_amd_module", True):
            from bdf_studio.core.gpu_detection import preferred_directml_device_id

            dml_id = preferred_directml_device_id()
        model_bytes = _build_diffsinger_like_onnx()
        model2_bytes = _build_tiny_acoustic_onnx()

        def _make_opts(provider_name: str) -> ort.SessionOptions:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = max(2, min(8, (os.cpu_count() or 4) // 2))
            opts.inter_op_num_threads = 1
            opts.log_severity_level = 3
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            opts.enable_mem_pattern = provider_name != "DmlExecutionProvider"
            return opts

        # CPU reference baseline
        cpu_sess = ort.InferenceSession(
            model_bytes,
            sess_options=_make_opts("CPUExecutionProvider"),
            providers=["CPUExecutionProvider"],
        )
        rng = np.random.default_rng(42)
        test_lengths = [128, 384, 768]
        inputs_by_len = {
            t: rng.standard_normal((1, 192, t)).astype(np.float32) * 0.5 for t in test_lengths
        }
        cpu_outputs: dict[int, np.ndarray] = {}
        cpu_times_ms: dict[int, float] = {}
        for t in test_lengths:
            x = inputs_by_len[t]
            _ = cpu_sess.run(None, {"x": x})[0]  # warmup
            t0 = time.perf_counter()
            for _ in range(3):
                y_cpu = cpu_sess.run(None, {"x": x})[0]
            cpu_times_ms[t] = round((time.perf_counter() - t0) * 1000.0 / 3.0, 2)
            cpu_outputs[t] = y_cpu

        target_gpu_ep = None
        if "DmlExecutionProvider" in available:
            target_gpu_ep = "DmlExecutionProvider"
        elif "CUDAExecutionProvider" in available:
            target_gpu_ep = "CUDAExecutionProvider"

        if target_gpu_ep is None:
            self.summary_facts["gpu_infer"] = f"无 GPU Provider (available={available})"
            self.record(
                "onnx_gpu_inference",
                "ONNX 真卡推理与精度压测",
                "FAIL",
                f"未发现 DmlExecutionProvider/CUDAExecutionProvider (available={available})",
                {"available_providers": available, "cpu_times_ms": cpu_times_ms},
            )
            return

        if target_gpu_ep == "CUDAExecutionProvider":
            try:
                from bdf_studio.engines.diffsinger import preload_ort_cuda_libraries

                preload_ort_cuda_libraries()
            except Exception:
                pass

        if target_gpu_ep == "DmlExecutionProvider" and dml_id is not None and dml_id >= 0:
            gpu_providers: list[Any] = [("DmlExecutionProvider", {"device_id": dml_id}), "CPUExecutionProvider"]
        else:
            gpu_providers = [target_gpu_ep, "CPUExecutionProvider"]

        results: dict[str, Any] = {
            "available_providers": available,
            "requested_providers": gpu_providers,
            "dml_device_id": dml_id,
            "cpu_times_ms": cpu_times_ms,
            "lengths": {},
        }

        # 4a. Default-option session test (mirrors DiffSingerEngine._probe_provider_runtime)
        probe_t0 = time.perf_counter()
        default_sess = ort.InferenceSession(
            model2_bytes,
            sess_options=_make_opts(target_gpu_ep),
            providers=[target_gpu_ep, "CPUExecutionProvider"],
        )
        results["default_provider_probe_active"] = list(default_sess.get_providers())
        results["default_provider_probe_ms"] = round((time.perf_counter() - probe_t0) * 1000.0, 2)

        # 4b. Main DiffSinger-like Conv/ConvTranspose/Sin/MatMul session with explicit device_id
        # Keep `default_sess` alive simultaneously to test multi-session coexistence!
        load_t0 = time.perf_counter()
        gpu_sess = ort.InferenceSession(
            model_bytes,
            sess_options=_make_opts(target_gpu_ep),
            providers=gpu_providers,
        )
        results["session_load_ms"] = round((time.perf_counter() - load_t0) * 1000.0, 2)
        active_eps = list(gpu_sess.get_providers())
        results["active_providers"] = active_eps
        ep_bound = target_gpu_ep in active_eps

        max_err_overall = 0.0
        all_finite = True
        shape_ok = True
        for t in test_lengths:
            x = inputs_by_len[t]
            _ = gpu_sess.run(None, {"x": x})[0]  # warmup (compiles DirectML metacommands / shader cache)
            t0 = time.perf_counter()
            for _ in range(5):
                y_gpu = gpu_sess.run(None, {"x": x})[0]
            gpu_ms = round((time.perf_counter() - t0) * 1000.0 / 5.0, 2)
            y_ref = cpu_outputs[t]
            finite = bool(np.all(np.isfinite(y_gpu)))
            same_shape = tuple(y_gpu.shape) == tuple(y_ref.shape)
            max_abs = float(np.max(np.abs(y_gpu - y_ref))) if same_shape else float("inf")
            mean_abs = float(np.mean(np.abs(y_gpu - y_ref))) if same_shape else float("inf")
            all_finite = all_finite and finite
            shape_ok = shape_ok and same_shape
            max_err_overall = max(max_err_overall, max_abs)
            results["lengths"][str(t)] = {
                "shape": list(y_gpu.shape),
                "shape_match": same_shape,
                "finite": finite,
                "max_abs_err": round(max_abs, 6),
                "mean_abs_err": round(mean_abs, 6),
                "gpu_ms": gpu_ms,
                "cpu_ms": cpu_times_ms[t],
                "speedup_vs_cpu": round(cpu_times_ms[t] / max(gpu_ms, 0.01), 2),
            }

        # Exercise secondary session concurrently (multi-session coexistence check)
        y2 = default_sess.run(None, {"x": inputs_by_len[128]})[0]
        results["secondary_session_finite"] = bool(np.all(np.isfinite(y2)))

        # Unload & reload check to confirm clean VRAM release
        del gpu_sess
        del default_sess
        gc.collect()
        re_sess = ort.InferenceSession(
            model2_bytes,
            sess_options=_make_opts(target_gpu_ep),
            providers=gpu_providers,
        )
        y_re = re_sess.run(None, {"x": inputs_by_len[128]})[0]
        results["reload_after_unload_ok"] = bool(np.all(np.isfinite(y_re)))
        del re_sess
        gc.collect()

        passed = (
            ep_bound
            and all_finite
            and shape_ok
            and max_err_overall < 5e-3
            and results["secondary_session_finite"]
            and results["reload_after_unload_ok"]
        )
        t768 = results["lengths"]["768"]
        self.summary_facts["gpu_infer"] = (
            f"{target_gpu_ep} {'通过' if passed else '失败'} "
            f"(T=768: GPU {t768['gpu_ms']}ms vs CPU {t768['cpu_ms']}ms, 最大误差 {max_err_overall:.2e})"
        )
        self.record(
            "onnx_gpu_inference",
            f"ONNX {target_gpu_ep} 真卡多算子/动态长度压测",
            "PASS" if passed else "FAIL",
            f"active={active_eps[0] if active_eps else 'none'}, "
            f"T=768 GPU {t768['gpu_ms']}ms vs CPU {t768['cpu_ms']}ms ({t768['speedup_vs_cpu']}x), "
            f"max_err={max_err_overall:.2e}, 多会话与重载={'通过' if results['reload_after_unload_ok'] else '失败'}",
            results,
        )

    # ------------------------------------------------------------------
    # Phase 5: Real DiffSingerEngine status & optional real synthesis
    # ------------------------------------------------------------------
    def phase_5_diffsinger_engine(self) -> None:
        import numpy as np
        import soundfile as sf

        from bdf_studio.core.diffsinger_library import is_vocoder_compatible
        from bdf_studio.core.models import Note, Project, Track, TrackType
        from bdf_studio.engines.diffsinger import DiffSingerEngine

        engine = DiffSingerEngine(data_dir=self.real_data_dir)
        try:
            st = engine.status()
            active_ep = st.get("active_provider")
            gpu_accel = bool(st.get("gpu_accelerated"))
            fallback_reason = str(st.get("last_fallback_reason") or "")
            vbs = engine.library.list_voicebanks()
            vocs = engine.library.list_vocoders()

            st_ok = gpu_accel and not fallback_reason and not st.get("onnxruntime_package_conflict")
            self.record(
                "diffsinger_engine_status",
                "DiffSingerEngine 引擎初始化与硬件探针",
                "PASS" if st_ok else "FAIL",
                f"active_provider={active_ep}, gpu_accelerated={gpu_accel}, "
                f"已装音色库={len(vbs)}, 声码器={len(vocs)}"
                + (f", fallback={fallback_reason}" if fallback_reason else ""),
                st,
            )

            # Find a ready voicebank + compatible vocoder if the user has already installed one
            pair = None
            for vb in vbs:
                if not vb.ready:
                    continue
                for voc in vocs:
                    if voc.ready and is_vocoder_compatible(vb, voc)[0]:
                        pair = (vb, voc)
                        break
                if pair is not None:
                    break

            if pair is None:
                self.record(
                    "diffsinger_real_synth",
                    "DiffSinger 真实音色库端到端合成测试",
                    "SKIP",
                    "当前尚未在软件内安装 DiffSinger 音色库（新安装属正常，上方真卡 ONNX 压测已覆盖核心算子）",
                    {
                        "voicebanks_found": [vb.name for vb in vbs],
                        "vocoders_found": [v.name for v in vocs],
                    },
                )
                return

            vb, voc = pair
            langs = [str(x).lower() for x in (vb.languages or [])]
            if any(x.startswith("zh") for x in langs):
                lang, lyrics = "zh", ["你", "好", "世", "界"]
            elif any(x.startswith("ja") or x == "jp" for x in langs):
                lang, lyrics = "ja", ["あ", "い", "う", "え"]
            else:
                lang, lyrics = (langs[0] if langs else "en"), ["la", "la", "la", "la"]

            notes = [
                Note(start_ticks=i * 480, duration_ticks=420, midi=60 + i * 2, lyric=lyr)
                for i, lyr in enumerate(lyrics)
            ]
            track = Track(
                name="SelfCheck Vocal",
                type=TrackType.VOCAL,
                language=lang,
                notes=notes,
                diffsinger_voicebank_id=vb.id,
                diffsinger_vocoder_id=voc.id,
                diffsinger_steps=8,
            )
            project = Project(title="AMD SelfCheck", bpm=120.0, tracks=[track])

            with tempfile.TemporaryDirectory(prefix="bdf-ds-synth-") as tmpdir:
                out_wav = Path(tmpdir) / "selfcheck_vocal.wav"
                t0 = time.perf_counter()
                res = engine.synthesize(project, track, out_wav, steps=8)
                wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                wav_data, wav_sr = sf.read(str(out_wav), dtype="float32")
                peak = float(np.max(np.abs(wav_data))) if wav_data.size else 0.0
                rms = float(np.sqrt(np.mean(np.square(wav_data)))) if wav_data.size else 0.0
                finite = bool(np.all(np.isfinite(wav_data)))
                cpu_fallbacks = sorted(Path(p).name for p in engine._cpu_fallback_models)
                synth_ok = finite and peak > 1e-3 and rms > 1e-4 and not cpu_fallbacks
                synth_status = "PASS" if synth_ok else ("WARN" if (finite and peak > 1e-3) else "FAIL")
                self.record(
                    "diffsinger_real_synth",
                    "DiffSinger 真实音色库端到端合成测试",
                    synth_status,
                    f"音色={vb.name}, 耗时={wall_ms}ms, 音频={len(wav_data)/max(1, wav_sr):.2f}s, "
                    f"peak={peak:.3f}, 子模型回退CPU={cpu_fallbacks or '无'}",
                    {
                        "voicebank": vb.name,
                        "vocoder": voc.name,
                        "language": lang,
                        "wall_ms": wall_ms,
                        "stage_timings_ms": res.stage_timings_ms,
                        "active_providers": list(engine._active_providers),
                        "cpu_fallback_models": cpu_fallbacks,
                        "last_fallback_reason": engine._last_fallback_reason,
                        "sample_rate": wav_sr,
                        "duration_s": round(len(wav_data) / max(1, wav_sr), 3),
                        "peak": round(peak, 4),
                        "rms": round(rms, 4),
                        "finite": finite,
                    },
                )
        finally:
            try:
                engine.shutdown()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Phase 6: Isolated local FastAPI server end-to-end smoke test
    # ------------------------------------------------------------------
    def phase_6_server_smoke(self) -> None:
        import httpx

        port = _pick_free_port()
        token = secrets.token_urlsafe(16)
        nonce = secrets.token_hex(8)
        with tempfile.TemporaryDirectory(prefix="bdf-selfcheck-srv-") as tmpdir:
            env = os.environ.copy()
            env["PYTHONPATH"] = str(self.app_root)
            env["PYTHONNOUSERSITE"] = "1"
            env.pop("PYTHONHOME", None)
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUNBUFFERED"] = "1"
            env["BDF_STUDIO_HOST"] = "127.0.0.1"
            env["BDF_STUDIO_PORT"] = str(port)
            env["BDF_STUDIO_DATA_DIR"] = tmpdir
            env["BDF_STUDIO_FRONTEND_DIST"] = str(self.app_root / "frontend" / "dist")
            env["BDF_STUDIO_DESKTOP_SHELL"] = "tauri"
            env["BDF_STUDIO_API_TOKEN"] = token
            env["BDF_STUDIO_HEALTH_NONCE"] = nonce
            if self.ffmpeg_bin and self.ffmpeg_bin.is_dir():
                env["PATH"] = f"{self.ffmpeg_bin};{env.get('PATH', '')}"

            cmd = [
                str(self.py_exe),
                "-m",
                "bdf_studio.server.app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--api-token",
                token,
            ]
            t0 = time.perf_counter()
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.app_root),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            base_url = f"http://127.0.0.1:{port}"
            headers = {"X-BDF-Studio-Token": token}
            server_info: dict[str, Any] = {"port": port}
            try:
                ready = False
                last_err = ""
                deadline = time.time() + 25.0
                while time.time() < deadline:
                    if proc.poll() is not None:
                        raise RuntimeError(f"后端进程提前退出 (code={proc.returncode})")
                    try:
                        r = httpx.get(f"{base_url}/api/health", timeout=2.0)
                        if r.status_code == 200:
                            body = r.json()
                            if body.get("ok") is True and body.get("health_nonce") == nonce:
                                ready = True
                                server_info["startup_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
                                server_info["health"] = body
                                break
                    except Exception as exc:
                        last_err = f"{type(exc).__name__}: {exc}"
                    time.sleep(0.25)

                if not ready:
                    raise TimeoutError(f"25 秒内未就绪 ({last_err})")

                r_root = httpx.get(f"{base_url}/", timeout=5.0)
                r_diag = httpx.get(f"{base_url}/api/system/diagnostics", headers=headers, timeout=10.0)
                r_ds = httpx.get(f"{base_url}/api/diffsinger/status", headers=headers, timeout=10.0)
                r_proj = httpx.get(f"{base_url}/api/projects", headers=headers, timeout=5.0)

                diag_json = r_diag.json() if r_diag.status_code == 200 else {}
                ds_json = r_ds.json() if r_ds.status_code == 200 else {}
                html_ok = r_root.status_code == 200 and ("<div id=\"root\"" in r_root.text or "<!doctype html" in r_root.text.lower())

                server_info["http_status"] = {
                    "/": r_root.status_code,
                    "/api/system/diagnostics": r_diag.status_code,
                    "/api/diffsinger/status": r_ds.status_code,
                    "/api/projects": r_proj.status_code,
                }
                server_info["frontend_html_ok"] = html_ok
                server_info["api_gpu"] = diag_json.get("gpu")
                server_info["api_diffsinger_status"] = ds_json

                all_200 = (
                    r_diag.status_code == 200
                    and r_ds.status_code == 200
                    and r_proj.status_code == 200
                    and (html_ok or self.mode == "dev")
                )
                self.summary_facts["server"] = (
                    f"{'通过' if all_200 else '异常'} (启动 {server_info.get('startup_ms')}ms)"
                )
                self.record(
                    "server_smoke",
                    "独立隔离后端服务与 API 冒烟测试",
                    "PASS" if all_200 else "FAIL",
                    f"启动耗时 {server_info.get('startup_ms')}ms, "
                    f"前端页面={'正常' if html_ok else '未挂载'}, "
                    f"diagnostics/diffsinger/projects API 均返回 200"
                    if all_200
                    else f"API 状态异常: {server_info['http_status']}",
                    server_info,
                )
            except Exception as exc:
                _kill_process_tree(proc)
                try:
                    out_txt, err_txt = proc.communicate(timeout=3)
                except Exception:
                    out_txt, err_txt = "", ""
                server_info["error"] = f"{type(exc).__name__}: {exc}"
                server_info["stdout_tail"] = out_txt.splitlines()[-30:]
                server_info["stderr_tail"] = err_txt.splitlines()[-40:]
                self.summary_facts["server"] = f"失败 ({exc})"
                self.record(
                    "server_smoke",
                    "独立隔离后端服务与 API 冒烟测试",
                    "FAIL",
                    f"启动或请求失败: {exc}",
                    server_info,
                )
            finally:
                _kill_process_tree(proc)

    # ------------------------------------------------------------------
    # Phase 7: Optional PyTorch / ROCm probe (for RX 7000/9000 & dev)
    # ------------------------------------------------------------------
    def phase_7_optional_torch_rocm(self) -> None:
        primary: dict[str, Any] = {}
        ensure_shim = None
        if getattr(self, "has_amd_module", True):
            from bdf_studio.core.gpu_detection import (
                detect_primary_gpu,
                ensure_windows_rocm_distributed_shim,
            )

            primary = detect_primary_gpu() or {}
            ensure_shim = ensure_windows_rocm_distributed_shim
        if importlib.util.find_spec("torch") is None:
            vendor = primary.get("vendor")
            rocm_sup = bool(primary.get("rocm_supported"))
            if vendor == "amd" and not rocm_sup:
                msg = "未安装 PyTorch（该卡为 DirectML 加速卡，不支持官方 Windows ROCm，无需安装 PyTorch）"
            else:
                msg = "未安装 PyTorch（如未安装 SoulX/ACE-Step AI 引擎属正常）"
            self.record("torch_optional", "可选 PyTorch / ROCm 状态", "INFO", msg, {"torch_installed": False})
            return

        import torch  # type: ignore

        info: dict[str, Any] = {
            "torch_installed": True,
            "torch_version": getattr(torch, "__version__", None),
            "torch_cuda_version": getattr(getattr(torch, "version", None), "cuda", None),
            "torch_hip_version": getattr(getattr(torch, "version", None), "hip", None),
            "cuda_is_available": bool(torch.cuda.is_available()),
        }
        if info["cuda_is_available"]:
            info["device_name"] = torch.cuda.get_device_name(0)
            info["device_capability"] = list(torch.cuda.get_device_capability(0))
            if info["torch_hip_version"] and ensure_shim is not None:
                info["rocm_distributed_shim_applied"] = ensure_shim()
            a = torch.randn((256, 256), device="cuda", dtype=torch.float32)
            b = torch.randn((256, 256), device="cuda", dtype=torch.float32)
            c = a @ b
            torch.cuda.synchronize()
            info["gpu_matmul_finite"] = bool(torch.isfinite(c).all().item())
            del a, b, c
            torch.cuda.empty_cache()
        self.record(
            "torch_optional",
            "可选 PyTorch / GPU 计算状态",
            "PASS" if (not info["cuda_is_available"] or info.get("gpu_matmul_finite")) else "FAIL",
            f"torch=={info['torch_version']}, cuda={info['torch_cuda_version']}, "
            f"hip={info['torch_hip_version']}, gpu_avail={info['cuda_is_available']}",
            info,
        )

    # ------------------------------------------------------------------
    # Phase 8: Existing BDF Studio desktop logs snapshot (read-only)
    # ------------------------------------------------------------------
    def phase_8_existing_logs(self) -> None:
        logs_dir = self.real_data_dir / "logs"
        sidecar = _tail_file_safe(logs_dir / "desktop_sidecar.log", max_lines=60)
        app_log = _tail_file_safe(logs_dir / "bdf-studio.log", max_lines=60)
        has_any = sidecar["exists"] or app_log["exists"]
        verbatim_leak = any("\\\\?\\" in line for line in sidecar.get("lines", []) if "Starting sidecar" in line)
        if not has_any:
            self.record(
                "desktop_logs",
                "桌面端历史运行日志检查",
                "INFO",
                "尚未生成桌面日志（说明主程序还未打开过，不影响本次自检）",
                {"logs_dir": str(logs_dir), "sidecar_exists": False, "app_log_exists": False},
            )
            return
        self.record(
            "desktop_logs",
            "桌面端历史运行日志检查",
            "WARN" if verbatim_leak else "PASS",
            f"已采集日志 (sidecar={sidecar['size_bytes']}B, app={app_log['size_bytes']}B)"
            + (" | 发现 \\\\?\\ 路径泄漏" if verbatim_leak else ""),
            {
                "logs_dir": str(logs_dir),
                "verbatim_path_leak": verbatim_leak,
                "desktop_sidecar_tail": sidecar,
                "bdf_studio_log_tail": app_log,
            },
        )

    def overall_verdict(self) -> str:
        statuses = {c["status"] for c in self.checks}
        if "FAIL" in statuses:
            return "FAIL"
        if "WARN" in statuses:
            return "PASS_WITH_WARNINGS"
        return "PASS"

    def render_report(self) -> str:
        verdict = self.overall_verdict()
        elapsed = (datetime.datetime.now() - self.started_at).total_seconds()
        lines: list[str] = [
            "=" * 78,
            "BDF Studio Windows AMD / DirectML Automated Self-Check Report",
            "=" * 78,
            f"Generated At : {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"Duration     : {elapsed:.1f}s",
            f"Overall      : {verdict}",
            f"Mode         : {self.summary_facts.get('mode', self.mode)}",
            f"App Version  : {self.summary_facts.get('app_version', 'unknown')}",
            f"OS           : {self.summary_facts.get('os', 'unknown')}",
            f"GPU          : {self.summary_facts.get('gpu', 'unknown')}",
            f"Driver       : {self.summary_facts.get('driver', 'unknown')}",
            f"GPU Infer    : {self.summary_facts.get('gpu_infer', 'unknown')}",
            f"Server Smoke : {self.summary_facts.get('server', 'unknown')}",
            "",
            "--- Checklist Summary ---",
        ]
        for item in self.checks:
            lines.append(f"[{item['status']:<4}] {item['title']} - {item['summary']}")
        lines.append("")
        lines.append("--- Detailed Technical Data (JSON) ---")
        lines.append(json.dumps(self.details, ensure_ascii=False, indent=2, default=str))
        lines.append("")
        return "\n".join(lines)

    def run_all(self) -> int:
        print("=" * 72, flush=True)
        print("  BDF Studio Windows A卡 / DirectML 全自动自检工具", flush=True)
        print("=" * 72, flush=True)
        print(f"运行模式: {self.mode} | Python: {self.py_exe}", flush=True)

        phases = [
            ("检查安装目录、系统运行库与内置 FFmpeg", self.phase_1_environment),
            ("检测 DXGI 显卡、显存与 AMD 驱动版本", self.phase_2_gpu_and_driver),
            ("验证系统诊断数据契约", self.phase_3_runtime_diagnostics),
            ("执行 ONNX GPU 真卡多算子与动态长度压测", self.phase_4_onnx_gpu_inference),
            ("检查 DiffSinger 引擎与本地音色库", self.phase_5_diffsinger_engine),
            ("启动隔离后端并验证核心 HTTP API", self.phase_6_server_smoke),
            ("检查可选 PyTorch / ROCm 状态", self.phase_7_optional_torch_rocm),
            ("采集历史桌面运行日志（只读）", self.phase_8_existing_logs),
        ]
        total = len(phases)
        for idx, (label, fn) in enumerate(phases, start=1):
            self._run_phase(idx, total, label, fn)

        verdict = self.overall_verdict()
        report_text = self.render_report()

        if self.args.out:
            report_path = Path(self.args.out).expanduser().resolve()
            report_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            desktop = _resolve_desktop_dir()
            stamp = self.started_at.strftime("%Y%m%d_%H%M%S")
            report_path = desktop / f"BDF_Studio_AMD_SelfCheck_{stamp}.txt"

        try:
            report_path.write_text(report_text, encoding="utf-8-sig")
        except OSError:
            fallback = Path(tempfile.gettempdir()) / report_path.name
            fallback.write_text(report_text, encoding="utf-8-sig")
            report_path = fallback

        print("\n" + "=" * 72, flush=True)
        if verdict == "PASS":
            print("  自检结论: 全部通过 (PASS)", flush=True)
        elif verdict == "PASS_WITH_WARNINGS":
            print("  自检结论: 基本通过，有少量提示项 (PASS_WITH_WARNINGS)", flush=True)
        else:
            print("  自检结论: 存在异常项 (FAIL) — 请把报告发给开发者排查", flush=True)
        print("=" * 72, flush=True)
        print(f"检测显卡 : {self.summary_facts.get('gpu', '未知')}", flush=True)
        print(f"真卡压测 : {self.summary_facts.get('gpu_infer', '未知')}", flush=True)
        print(f"后端冒烟 : {self.summary_facts.get('server', '未知')}", flush=True)
        print(f"报告文件 : {report_path}", flush=True)
        print("\n直接把上面这个 .txt 报告文件发回去即可，无需手动截图！", flush=True)

        if not self.args.no_explorer and os.name == "nt":
            try:
                safe_path = str(report_path).replace('"', "")
                subprocess.Popen(
                    f'explorer.exe /select,"{safe_path}"',
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass

        return 0 if verdict != "FAIL" else 1


def main() -> int:
    _configure_console()
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("positional", nargs="*")
    parser.add_argument("--no-pause", action="store_true")
    parser.add_argument("--no-explorer", action="store_true")
    parser.add_argument("--dev", action="store_true")
    parser.add_argument("--out", default="")
    args, _unknown = parser.parse_known_args()
    runner = SelfCheckRunner(args)
    return runner.run_all()


if __name__ == "__main__":
    raise SystemExit(main())
