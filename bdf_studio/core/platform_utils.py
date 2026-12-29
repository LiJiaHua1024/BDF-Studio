"""Cross-platform filesystem, locking, process, and encoding utilities."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def is_windows() -> bool:
    """Return True when running on Windows (helper for clean cross-platform testing)."""
    return os.name == "nt"


def subprocess_no_window_kwargs() -> dict[str, int]:
    """Suppress transient Windows console windows for background helper subprocesses."""
    if not is_windows():
        return {}
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return {"creationflags": flag} if flag else {}


def env_get(name: str, default: str | None = None) -> str | None:
    """Read a ``BDF_STUDIO_*`` environment variable with cross-OS lowercase fallback."""
    suffix = str(name)
    if suffix.startswith("BDF_STUDIO_"):
        suffix = suffix[len("BDF_STUDIO_") :]
    elif suffix.startswith("bdf_studio_"):
        suffix = suffix[len("bdf_studio_") :]
    primary = os.environ.get(f"BDF_STUDIO_{suffix}")
    if primary is not None:
        return primary
    lower_alias = os.environ.get(f"bdf_studio_{suffix.lower()}")
    if lower_alias is not None:
        return lower_alias
    return default


_WINDOWS_RESERVED_NAMES = frozenset({
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})

_SAFE_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def safe_project_id(project_id: str) -> str:
    """Validate and return a safe single-component project identifier."""
    candidate = str(project_id or "")
    if not _SAFE_PROJECT_ID_RE.fullmatch(candidate) or candidate.upper() in _WINDOWS_RESERVED_NAMES:
        raise ValueError("Invalid project id")
    return candidate


def acquire_file_lock(handle, *, timeout_s: float | None = 30.0) -> None:
    """Acquire a cross-process advisory/byte-range file lock with an optional timeout."""
    try:
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b"\0")
            handle.flush()
    except OSError:
        pass
    deadline = None if timeout_s is None else (time.monotonic() + max(0.0, float(timeout_s)))
    if is_windows():
        import msvcrt

        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for file lock") from exc
                time.sleep(0.05)
    else:
        import fcntl

        if deadline is None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            return
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for file lock") from exc
                time.sleep(0.05)


def release_file_lock(handle) -> None:
    """Release a cross-process file lock acquired by ``acquire_file_lock``."""
    try:
        if is_windows():
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@contextmanager
def exclusive_file_lock(lock_path: Path, *, timeout_s: float | None = 30.0) -> Iterator[None]:
    """Context manager holding a cross-platform exclusive lock on ``lock_path``."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        acquire_file_lock(handle, timeout_s=timeout_s)
        try:
            yield
        finally:
            release_file_lock(handle)


def atomic_replace(
    source: Path,
    destination: Path,
    *,
    retries: int = 8,
    delay_s: float = 0.03,
) -> None:
    """Replace ``destination`` with ``source``, retrying transient Windows share/AV locks.

    Windows ``MoveFileExW`` cannot replace a destination that is open anywhere,
    even when every reader grants ``FILE_SHARE_DELETE``. When the direct replace
    is blocked, fall back to renaming the destination aside first (which only
    requires delete sharing), moving the source into place, and deleting the
    old file. Readers use ``read_text_shared`` so they never pin the file.
    """
    src = Path(source)
    dst = Path(destination)
    if dst.exists() and dst.is_dir():
        raise IsADirectoryError(f"cannot atomically replace directory: {dst.name}")
    last_error: PermissionError | None = None
    for attempt in range(retries + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_error = exc
        if is_windows():
            if dst.exists() and dst.is_dir():
                raise IsADirectoryError(f"cannot atomically replace directory: {dst.name}")
            backup = dst.with_name(f".{dst.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.old")
            moved_aside = False
            try:
                os.rename(dst, backup)
                moved_aside = True
            except FileNotFoundError:
                try:
                    os.rename(src, dst)
                    return
                except (PermissionError, OSError) as exc:
                    if isinstance(exc, PermissionError):
                        last_error = exc
            except PermissionError as exc:
                last_error = exc
            if moved_aside:
                try:
                    os.rename(src, dst)
                except OSError as exc:
                    if isinstance(exc, PermissionError):
                        last_error = exc
                    try:
                        os.replace(backup, dst)
                    except OSError:
                        # Preserve the backup file on disk on double failure so the
                        # original destination content is never permanently destroyed.
                        pass
                else:
                    try:
                        backup.unlink(missing_ok=True)
                    except OSError:
                        pass
                    return
        if attempt >= retries:
            break
        time.sleep(delay_s * (attempt + 1))
    if last_error is not None:
        raise last_error


def read_text_shared(path: Path | str, encoding: str = "utf-8") -> str:
    """Read text while permitting concurrent atomic replacement on Windows.

    CPython's ``open`` omits ``FILE_SHARE_DELETE`` on Windows, so any reader
    holding the destination open blocks ``os.replace`` with Access Denied.
    Opening with delete+write sharing lets atomic saves proceed; readers see
    either the old or the new contents, never a partial write.
    """
    target = Path(path)
    if not is_windows():
        with target.open("r", encoding=encoding) as handle:
            return handle.read()
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    generic_read = 0x80000000
    share_read_write_delete = 0x1 | 0x2 | 0x4
    open_existing = 3
    invalid = ctypes.c_void_p(-1).value
    handle = None
    # During the Windows atomic-rename fallback the destination briefly does
    # not exist; retry that window instead of failing the reader.
    for attempt in range(20):
        handle = kernel32.CreateFileW(
            str(target), generic_read, share_read_write_delete, None, open_existing, 0, None
        )
        if handle and handle != invalid:
            break
        error = ctypes.get_last_error()
        if error not in (2, 32) or attempt == 19:  # ERROR_FILE_NOT_FOUND, ERROR_SHARING_VIOLATION
            raise ctypes.WinError(error)
        time.sleep(0.005)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except Exception:
        kernel32.CloseHandle(handle)
        raise
    with os.fdopen(fd, "rb") as stream:
        return stream.read().decode(encoding)


def atomic_write_text(
    path: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    fsync: bool = True,
) -> None:
    """Write text atomically using a unique sibling temporary file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with temporary.open("w", encoding=encoding, newline="") as handle:
            handle.write(content)
            if fsync:
                handle.flush()
                os.fsync(handle.fileno())
        atomic_replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    fsync: bool = True,
) -> Path:
    """Write binary bytes atomically using a unique sibling temporary file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(data)
            if fsync:
                handle.flush()
                os.fsync(handle.fileno())
        atomic_replace(temporary, target)
        return target
    finally:
        temporary.unlink(missing_ok=True)


def atomic_copy_file(src: Path | str, dst: Path | str) -> Path:
    """Copy a file to a destination atomically via a sibling temporary file."""
    source = Path(src)
    target = Path(dst)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.stem}.{uuid.uuid4().hex}.tmp{target.suffix or '.bin'}")
    try:
        shutil.copyfile(source, temporary)
        atomic_replace(temporary, target)
        return target
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _trim_to_utf8_bytes(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def sanitize_filename_component(
    name: str,
    fallback: str = "file",
    *,
    preserve_spaces: bool = False,
    max_length: int = 180,
) -> str:
    """Return a single path-safe filename component valid on both POSIX and Windows."""
    raw = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip().rstrip(" .")
    cleaned = "".join(
        "_"
        if (ch in '<>:"/\\|?*' or ord(ch) < 32 or (not preserve_spaces and ch.isspace()))
        else ch
        for ch in raw
    )
    cleaned = cleaned.strip().rstrip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return fallback

    dot_idx = cleaned.rfind(".")
    if dot_idx > 0:
        stem, suffix = cleaned[:dot_idx], cleaned[dot_idx:]
    else:
        stem, suffix = cleaned, ""

    first_part = cleaned.split(".", 1)[0].rstrip(" .").upper()
    if first_part in _WINDOWS_RESERVED_NAMES:
        stem = "_" + stem

    max_bytes = max(1, int(max_length))
    if len(stem.encode("utf-8")) + len(suffix.encode("utf-8")) > max_bytes:
        if len(suffix.encode("utf-8")) >= max_bytes:
            suffix = _trim_to_utf8_bytes(suffix, max(0, max_bytes - 1))
        stem = _trim_to_utf8_bytes(stem, max(1, max_bytes - len(suffix.encode("utf-8"))))

    result = (stem + suffix).rstrip(" .")
    if not result or result in {".", ".."}:
        return fallback
    return result


def is_absolute_filesystem_path(raw: str) -> bool:
    """Return True if ``raw`` is an absolute POSIX, Windows drive, or UNC filesystem path."""
    if not isinstance(raw, str) or not raw:
        return False
    if any(ch in raw for ch in ("\0", "\r", "\n")):
        return False
    if "://" in raw:
        return False
    if raw.startswith("/") or raw.startswith("\\\\"):
        return True
    if len(raw) >= 3 and raw[0].isascii() and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("/", "\\"):
        return True
    return False


def ffmpeg_filter_path(path: Path | str) -> str:
    """Escape a filesystem path as an unquoted FFmpeg filtergraph option value."""
    text = str(path).replace("\\", "/")
    # FFmpeg parses filter option values first (where ':', apostrophe, and
    # backslash are significant) and then the enclosing filtergraph (where the
    # escape characters themselves plus [],; are significant). Apply both
    # escaping passes instead of shell-style single-quote concatenation, which
    # FFmpeg does not implement and which drops apostrophes in real paths.
    option_escaped = text.replace(":", "\\:").replace("'", "\\'").replace("=", "\\=")
    return (
        option_escaped.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace(",", "\\,")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace(";", "\\;")
    )


def default_karaoke_font_family() -> str:
    """Return the default system UI/CJK font family for ASS karaoke subtitle rendering."""
    if is_windows():
        return "Microsoft YaHei"
    if sys.platform == "darwin":
        return "PingFang SC"
    return "Noto Sans CJK SC"


def utf8_subprocess_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of environment variables with UTF-8 enforced for Python child processes."""
    env = dict(base if base is not None else os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for data_key in ("BDF_STUDIO_DATA_DIR",):
        raw_data = env.get(data_key)
        if raw_data:
            cleaned = strip_windows_verbatim_prefix(raw_data) if is_windows() else raw_data
            env[data_key] = str(Path(cleaned).expanduser().resolve())
    if is_windows():
        for path_list_key in ("PATH", "PYTHONPATH"):
            raw_list = env.get(path_list_key)
            if raw_list:
                env[path_list_key] = os.pathsep.join(
                    strip_windows_verbatim_prefix(part) for part in raw_list.split(os.pathsep)
                )
        for path_key in (
            "PYTHONHOME",
            "BDF_STUDIO_FRONTEND_DIST",
            "TMP",
            "TEMP",
            "USERPROFILE",
            "HOME",
        ):
            raw_val = env.get(path_key)
            if raw_val:
                env[path_key] = strip_windows_verbatim_prefix(raw_val)
    return env


_WINDOWS_SAFE_PATH_THRESHOLD = 248


def strip_windows_verbatim_prefix(path_str: str) -> str:
    """Strip Win32 verbatim ``\\\\?\\`` prefixes when safely under MAX_PATH.

    Native Win32 APIs in Tauri/Rust return ``\\\\?\\C:\\...`` paths; forwarding
    them into Python ``sys.path`` breaks third-party packages like ``g2pM`` that
    concatenate ``os.path.dirname(__file__) + "/digest_cedict.pkl"`` because
    Win32 ``CreateFileW`` rejects forward slashes in verbatim extended paths.
    """
    text = str(path_str or "")
    if text.startswith("\\\\?\\UNC\\") or text.startswith("\\\\?\\unc\\"):
        normalized = "\\\\" + text[8:]
        return normalized if len(normalized) < _WINDOWS_SAFE_PATH_THRESHOLD else text
    if text.startswith("\\\\?\\"):
        normalized = text[4:]
        return normalized if len(normalized) < _WINDOWS_SAFE_PATH_THRESHOLD else text
    return text


def sanitize_windows_verbatim_runtime_paths() -> list[str]:
    """Normalize ``\\\\?\\`` prefixes out of ``sys.path`` and key env vars on Windows."""
    if not is_windows():
        return list(sys.path)

    cleaned_sys_path = [strip_windows_verbatim_prefix(entry) for entry in sys.path]
    sys.path[:] = cleaned_sys_path

    for key in (
        "PYTHONPATH",
        "BDF_STUDIO_DATA_DIR",
        "BDF_STUDIO_FRONTEND_DIST",
        "TMP",
        "TEMP",
    ):
        raw = os.environ.get(key)
        if not raw:
            continue
        if key == "PYTHONPATH":
            parts = [strip_windows_verbatim_prefix(part) for part in raw.split(os.pathsep)]
            os.environ[key] = os.pathsep.join(parts)
        else:
            os.environ[key] = strip_windows_verbatim_prefix(raw)
    return cleaned_sys_path


def configure_utf8_stdio() -> None:
    """Ensure stdout/stderr use UTF-8 on Windows consoles without failing on restricted streams."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def find_nvidia_smi() -> str | None:
    """Locate ``nvidia-smi`` on PATH or standard Windows NVIDIA driver locations."""
    executable = shutil.which("nvidia-smi")
    if executable:
        return executable
    if is_windows():
        candidates = (
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "NVIDIA Corporation"
            / "NVSMI"
            / "nvidia-smi.exe",
        )
        for candidate in candidates:
            try:
                if candidate.is_file():
                    return str(candidate)
            except OSError:
                continue
    return None


def uvicorn_loop_options() -> dict[str, str]:
    """Extra `uvicorn.run` arguments that pick the event loop for this platform.

    On Windows uvicorn defaults to the Proactor loop, whose accept loop closes the listening socket
    when a queued client resets its connection (WinError 64). The server then stays alive but can no
    longer be reached. The selector loop handles that per connection; BDF Studio servers do not use
    asyncio subprocesses, which are the feature the selector loop lacks on Windows.
    """
    return {"loop": "asyncio:SelectorEventLoop"} if is_windows() else {}


def find_git() -> str | None:
    """Locate ``git`` on PATH or standard Windows Git installation directories."""
    if shutil.which("git"):
        return "git"
    if is_windows():
        candidates: list[Path] = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "cmd" / "git.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "git.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Git" / "cmd" / "git.exe",
        ]
        local_app_data = os.environ.get("LocalAppData")
        if local_app_data:
            candidates.append(Path(local_app_data) / "Programs" / "Git" / "cmd" / "git.exe")
        user_profile = os.environ.get("USERPROFILE")
        if user_profile:
            candidates.append(Path(user_profile) / "scoop" / "shims" / "git.exe")
        for candidate in candidates:
            try:
                if candidate.is_file():
                    return str(candidate)
            except OSError:
                continue
    return None


def ffmpeg_install_hint(feature: str = "") -> str:
    """Return a platform-appropriate actionable hint for installing full FFmpeg."""
    detail = f" with {feature}" if feature else ""
    if is_windows():
        return (
            f"Install FFmpeg full build{detail} on Windows "
            "(e.g. `winget install Gyan.FFmpeg`) and restart your terminal so ffmpeg/ffprobe are in PATH."
        )
    return f"install ffmpeg{detail}"


def query_windows_memory_commit(*, force: bool = False) -> dict[str, float] | None:
    """Return Windows physical RAM, commit limit, and pagefile headroom in GiB."""
    if not force and not is_windows():
        return None
    try:
        import ctypes

        class PerformanceInformation(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("CommitTotal", ctypes.c_size_t),
                ("CommitLimit", ctypes.c_size_t),
                ("CommitPeak", ctypes.c_size_t),
                ("PhysicalTotal", ctypes.c_size_t),
                ("PhysicalAvailable", ctypes.c_size_t),
                ("SystemCache", ctypes.c_size_t),
                ("KernelTotal", ctypes.c_size_t),
                ("KernelPaged", ctypes.c_size_t),
                ("KernelNonpaged", ctypes.c_size_t),
                ("PageSize", ctypes.c_size_t),
                ("HandleCount", ctypes.c_ulong),
                ("ProcessCount", ctypes.c_ulong),
                ("ThreadCount", ctypes.c_ulong),
            ]

        info = PerformanceInformation()
        info.cb = ctypes.sizeof(info)
        if not ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(info), info.cb):
            return None
        page_size = int(info.PageSize) or 4096
        gib = float(1024**3)
        physical_total_gb = int(info.PhysicalTotal) * page_size / gib
        commit_limit_gb = int(info.CommitLimit) * page_size / gib
        headroom_gb = max(0.0, (int(info.CommitLimit) - int(info.PhysicalTotal)) * page_size / gib)
        return {
            "physical_total_gb": round(physical_total_gb, 2),
            "commit_limit_gb": round(commit_limit_gb, 2),
            "pagefile_headroom_gb": round(headroom_gb, 2),
        }
    except Exception:
        return None


def windows_msvc_install_hint() -> str:
    """Return the winget command to install MSVC C++ Build Tools on Windows."""
    return (
        'winget install Microsoft.VisualStudio.2022.BuildTools --override '
        '"--quiet --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"'
    )


def runtime_cache_dir(subdir: str = "") -> Path:
    """Return a persistent user-scoped cache directory for compiled graphs and ORT artifacts."""
    explicit = (env_get("BDF_STUDIO_CACHE_DIR", "") or "").strip()
    if explicit:
        base = Path(explicit).expanduser()
    elif is_windows():
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = (Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")) / "bdf-studio" / "cache"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "bdf-studio"
    else:
        xdg_cache = os.environ.get("XDG_CACHE_HOME")
        base = (Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")) / "bdf-studio"
    target = base / subdir if subdir else base
    target.mkdir(parents=True, exist_ok=True)
    return target


def _is_ascii_path(path: Path) -> bool:
    return str(path).isascii()


def configure_torch_compile_cache(subdir: str = "torchinductor") -> Path:
    """Configure persistent TorchInductor/Triton disk caches (ASCII-safe on Windows)."""
    import tempfile

    def _safe_mkdir(path: Path) -> bool:
        try:
            path.mkdir(parents=True, exist_ok=True)
            return True
        except OSError:
            return False

    existing = (os.environ.get("TORCHINDUCTOR_CACHE_DIR") or "").strip()
    if existing:
        cache_dir = Path(existing).expanduser()
        if not _safe_mkdir(cache_dir):
            fallback = Path(tempfile.gettempdir()) / "bdf-studio-cache" / subdir
            if _safe_mkdir(fallback):
                cache_dir = fallback
                os.environ["TORCHINDUCTOR_CACHE_DIR"] = str(cache_dir)
    else:
        explicit = (env_get("BDF_STUDIO_TORCH_CACHE_DIR", "") or "").strip()
        if explicit:
            cache_dir = Path(explicit).expanduser()
            if not _safe_mkdir(cache_dir):
                fallback = Path(tempfile.gettempdir()) / "bdf-studio-cache" / subdir
                if _safe_mkdir(fallback):
                    cache_dir = fallback
        else:
            try:
                candidate = runtime_cache_dir(subdir)
            except OSError:
                candidate = Path(tempfile.gettempdir()) / "bdf-studio-cache" / subdir
                _safe_mkdir(candidate)
            if is_windows() and not _is_ascii_path(candidate):
                # Triton / MSVC cl.exe on Windows can fail or generate broken paths when
                # cache directories contain non-ASCII characters (e.g. CJK user profiles).
                program_data = os.environ.get("ProgramData")
                fallbacks = []
                if program_data:
                    fallbacks.append(Path(program_data) / "bdf-studio" / "cache" / subdir)
                drive = Path.home().drive or "C:"
                fallbacks.append(Path(f"{drive}/bdf_studio_cache") / subdir)
                chosen: Path | None = None
                for fb in fallbacks:
                    if not _is_ascii_path(fb):
                        continue
                    try:
                        fb.mkdir(parents=True, exist_ok=True)
                        probe = fb / f".probe_{os.getpid()}"
                        probe.write_bytes(b"ok")
                        probe.unlink(missing_ok=True)
                        chosen = fb
                        break
                    except OSError:
                        continue
                cache_dir = chosen or candidate
            else:
                cache_dir = candidate
        os.environ["TORCHINDUCTOR_CACHE_DIR"] = str(cache_dir)
    os.environ.setdefault("TORCHINDUCTOR_FX_GRAPH_CACHE", "1")
    if not os.environ.get("TRITON_CACHE_DIR"):
        triton_dir = cache_dir.parent / "triton"
        if _safe_mkdir(triton_dir):
            os.environ["TRITON_CACHE_DIR"] = str(triton_dir)
    return cache_dir


