"""In-app AI engine bootstrap process manager with SSE progress streaming."""
from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from bdf_studio.core.desktop_logging import redact_log_text
from bdf_studio.core.engine_env import (
    engine_cache_dir,
    engine_env_summary,
    engine_manifest_path,
    engine_python_executable,
    engine_subprocess_env,
    ensure_engine_python_env,
    external_dir,
    get_engine_settings,
    invalidate_engine_env_cache,
    is_bundled_runtime,
    probe_engine_env,
)
from bdf_studio.core.gpu_detection import AMD_WINDOWS_MIN_DRIVER, detect_primary_gpu
from bdf_studio.core.platform_utils import (
    env_get,
    find_nvidia_smi,
    is_windows,
    sanitize_windows_verbatim_runtime_paths,
    utf8_subprocess_env,
)
from bdf_studio.core.runtime_diagnostics import _redact_string_paths
from bdf_studio.engines.processes import popen_kwargs, terminate_process_tree

sanitize_windows_verbatim_runtime_paths()

TRUSTED_HF_HOSTS = frozenset({"huggingface.co", "hf-mirror.com"})
TRUSTED_PYPI_HOSTS = frozenset(
    {
        "pypi.org",
        "pypi.tuna.tsinghua.edu.cn",
        "mirrors.aliyun.com",
        "pypi.mirrors.ustc.edu.cn",
        "mirrors.cloud.tencent.com",
        "mirror.sjtu.edu.cn",
        "mirrors.bfsu.edu.cn",
        "download.pytorch.org",
        "repo.radeon.com",
    }
)


def _extra_allowed_install_hosts() -> frozenset[str]:
    raw = str(env_get("BDF_STUDIO_ALLOWED_INSTALL_HOSTS", "") or "").strip()
    if not raw:
        return frozenset()
    return frozenset(host.strip().lower() for host in raw.split(",") if host.strip())


def validate_installer_url(raw: str, *, allowed_hosts: frozenset[str], label: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ValueError(f"untrusted {label} URL: whitespace or control characters are not allowed")
    parsed = urlparse(text)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"untrusted {label} URL: only HTTPS endpoints are allowed")
    if parsed.username or parsed.password:
        raise ValueError(f"untrusted {label} URL: embedded credentials are not allowed")
    if parsed.query or parsed.fragment:
        raise ValueError(f"untrusted {label} URL: query parameters and fragments are not allowed")
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname not in (allowed_hosts | _extra_allowed_install_hosts()):
        raise ValueError(f"untrusted {label} URL host '{hostname or '<empty>'}' is not in the allowlist")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"untrusted {label} URL: invalid port") from exc
    if port is not None and port != 443:
        raise ValueError(f"untrusted {label} URL: only the default HTTPS port 443 is allowed")
    return text

_STEP_RE = re.compile(r"^\[BDF_STUDIO_STEP\s+(\d+)/(\d+)\]\s*(.+)$")
_PROGRESS_LINE_RE = re.compile(r"(?:\d+%\||Fetching \d+ files|Downloading )")
_MAX_LOG_LINES = 250
_MAX_LOG_LINE_CHARS = 2000
_PUBLISH_INTERVAL_S = 0.25


def _sanitize_installer_text(raw: str) -> str:
    text = redact_log_text(_redact_string_paths(str(raw or "").rstrip("\r\n")))
    if len(text) > _MAX_LOG_LINE_CHARS:
        text = text[: _MAX_LOG_LINE_CHARS - 1] + "…"
    return text


class BootstrapInstallManager:
    """Runs `scripts/bootstrap_models.py` as a supervised background task."""

    def __init__(
        self,
        repo_root: Path,
        event_bus: Any,
        *,
        data_dir: Path | None = None,
        command_builder: Callable[..., list[str]] | None = None,
        on_completed: Callable[[], None] | None = None,
        redact_remote_paths: Callable[[], bool] | None = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.event_bus = event_bus
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self._command_builder = command_builder
        self._on_completed = on_completed
        self._redact_remote_paths = redact_remote_paths
        self._lock = threading.RLock()
        self._process: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._cancel_requested = False
        self._last_publish_at = 0.0

        self._id: str | None = None
        self._status = "idle"
        self._profile = "vocal"
        self._use_china_mirror = False
        self._install_deps = True
        self._progress = 0.0
        self._stage = ""
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._exit_code: int | None = None
        self._error: str | None = None
        self._logs: list[str] = []
        self._restart_recommended = False

    def _default_command(
        self,
        *,
        profile: str,
        use_china_mirror: bool,
        install_deps: bool,
        hf_endpoint: str,
        pypi_mirror: str,
        target_python: str | None = None,
    ) -> list[str]:
        script_path = self.repo_root / "scripts" / "bootstrap_models.py"
        if not script_path.is_file():
            cwd_candidate = Path.cwd() / "scripts" / "bootstrap_models.py"
            if cwd_candidate.is_file():
                script_path = cwd_candidate
        bundled = is_bundled_runtime()
        py_exe = target_python or (
            engine_python_executable(self.data_dir)
            if bundled and profile in {"vocal", "full"}
            else sys.executable
        )
        if profile == "directml":
            # DirectML DiffSinger inference always runs in the host/bundled base runtime
            # rather than the isolated CUDA/ROCm worker environment.
            cmd = [sys.executable, "-u", str(script_path), "--ensure-ort-dml"]
            resolved_pypi = pypi_mirror.strip() or (
                "https://pypi.tuna.tsinghua.edu.cn/simple" if use_china_mirror else ""
            )
            if resolved_pypi:
                cmd.extend(["--pypi-mirror", resolved_pypi])
            return cmd
        cmd = [
            py_exe,
            "-u",
            str(script_path),
            "--profile",
            profile,
        ]
        if bundled:
            cmd.extend(
                [
                    "--app-root",
                    str(self.repo_root),
                    "--external-dir",
                    str(external_dir(self.data_dir)),
                    "--cache-dir",
                    str(engine_cache_dir(self.data_dir)),
                    "--manifest-path",
                    str(engine_manifest_path(self.data_dir)),
                    "--no-editable-self",
                ]
            )
        if install_deps:
            cmd.append("--install-deps")
        resolved_hf = hf_endpoint.strip() or ("https://hf-mirror.com" if use_china_mirror else "")
        resolved_pypi = pypi_mirror.strip() or (
            "https://pypi.tuna.tsinghua.edu.cn/simple" if use_china_mirror else ""
        )
        if resolved_hf:
            cmd.extend(["--hf-endpoint", resolved_hf])
        if resolved_pypi:
            cmd.extend(["--pypi-mirror", resolved_pypi])
        return cmd

    def is_running(self) -> bool:
        with self._lock:
            return self._status == "running" or (self._thread is not None and self._thread.is_alive())

    def _build_status_payload_locked(self, env_info: dict[str, Any], redact: bool) -> dict[str, Any]:
        payload = {
            "id": self._id,
            "status": self._status,
            "profile": self._profile,
            "use_china_mirror": self._use_china_mirror,
            "install_deps": self._install_deps,
            "progress": round(self._progress, 4),
            "stage": self._stage,
            "started_at": self._started_at,
            "finished_at": self._finished_at,
            "exit_code": self._exit_code,
            "error": self._error,
            "logs": list(self._logs),
            "restart_recommended": self._restart_recommended,
            "ai_root": env_info["ai_root"],
            "previous_ai_root": env_info["previous_ai_root"],
            "previous_ai_root_has_files": env_info["previous_ai_root_has_files"],
            "engine_env_dir": env_info["env_dir"],
            "external_dir": env_info["external_dir"],
            "isolated_engine_env": env_info["isolated"],
            "installed_profile": env_info["installed_profile"],
            "engine_abi_compatible": env_info["abi_compatible"],
            "needs_upgrade": env_info["needs_upgrade"],
        }
        if redact:
            for field in ("ai_root", "previous_ai_root", "engine_env_dir", "external_dir"):
                if payload.get(field):
                    payload[field] = "[redacted]"
        return payload

    def status_dict(self) -> dict[str, Any]:
        env_info = engine_env_summary(data_dir=self.data_dir)
        redact = bool(self._redact_remote_paths is not None and self._redact_remote_paths())
        with self._lock:
            return self._build_status_payload_locked(env_info, redact)

    def _publish(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_publish_at < _PUBLISH_INTERVAL_S:
            return
        self._last_publish_at = now
        snapshot = self.status_dict()
        if self.event_bus is not None:
            self.event_bus.publish("system_install", snapshot)

    def _append_log_locked(self, line: str) -> None:
        text = _sanitize_installer_text(line)
        if not text:
            return
        if self._logs and _PROGRESS_LINE_RE.search(text) and _PROGRESS_LINE_RE.search(self._logs[-1]):
            self._logs[-1] = text
        else:
            self._logs.append(text)
            if len(self._logs) > _MAX_LOG_LINES:
                del self._logs[: len(self._logs) - _MAX_LOG_LINES]

        match = _STEP_RE.match(text.strip())
        if match:
            current = int(match.group(1))
            total = max(1, int(match.group(2)))
            stage_text = _sanitize_installer_text(match.group(3).strip())
            self._stage = stage_text
            self._progress = max(self._progress, min(0.95, 0.05 + 0.88 * (current - 1) / total))

    def start(
        self,
        *,
        profile: str = "vocal",
        use_china_mirror: bool = False,
        install_deps: bool = True,
        hf_endpoint: str = "",
        pypi_mirror: str = "",
    ) -> dict[str, Any]:
        sanitize_windows_verbatim_runtime_paths()
        normalized_profile = str(profile or "vocal").strip().lower()
        if normalized_profile not in {"vocal", "full", "directml"}:
            raise ValueError(f"unsupported install profile: {profile!r}")

        if (
            self._command_builder is None
            and is_windows()
            and normalized_profile in {"vocal", "full"}
            and install_deps
        ):
            host_gpu = detect_primary_gpu()
            if host_gpu is not None and host_gpu.get("vendor") != "nvidia":
                if host_gpu.get("vendor") == "amd" and host_gpu.get("rocm_supported"):
                    if host_gpu.get("driver_ok") is False:
                        raise ValueError(
                            f"AMD graphics driver {host_gpu.get('driver_version')} is outdated; "
                            f"update AMD Adrenalin to {AMD_WINDOWS_MIN_DRIVER} or later before installing."
                        )
                elif not host_gpu.get("compute_supported"):
                    raise ValueError(
                        f"{host_gpu.get('name') or 'Current GPU'} does not support SoulX-Singer or ACE-Step 1.5."
                    )

        normalized_hf = validate_installer_url(
            hf_endpoint,
            allowed_hosts=TRUSTED_HF_HOSTS,
            label="hf_endpoint",
        )
        normalized_pypi = validate_installer_url(
            pypi_mirror,
            allowed_hosts=TRUSTED_PYPI_HOSTS,
            label="pypi_mirror",
        )

        builder = self._command_builder or self._default_command
        prepare_isolated_env = (
            self._command_builder is None
            and is_bundled_runtime()
            and normalized_profile in {"vocal", "full"}
        )
        cmd = builder(
            profile=normalized_profile,
            use_china_mirror=bool(use_china_mirror),
            install_deps=bool(install_deps),
            hf_endpoint=normalized_hf,
            pypi_mirror=normalized_pypi,
        )
        if prepare_isolated_env:
            had_torch_before = bool(probe_engine_env(data_dir=self.data_dir).get("torch", {}).get("installed"))
        else:
            had_torch_before = importlib.util.find_spec("torch") is not None

        env_info = engine_env_summary(data_dir=self.data_dir)
        redact = bool(self._redact_remote_paths is not None and self._redact_remote_paths())
        start_error: Exception | None = None
        started_snapshot: dict[str, Any] | None = None
        with self._lock:
            if self._status == "running" or (self._thread is not None and self._thread.is_alive()):
                raise RuntimeError("model installation is already running")
            run_id = f"install_{uuid.uuid4().hex[:12]}"
            self._id = run_id
            self._status = "running"
            self._profile = normalized_profile
            self._use_china_mirror = bool(use_china_mirror)
            self._install_deps = bool(install_deps)
            self._progress = 0.02
            self._stage = "Starting installer..."
            self._started_at = time.time()
            self._finished_at = None
            self._exit_code = None
            self._error = None
            self._logs = []
            self._restart_recommended = False
            self._cancel_requested = False
            self._process = None

            thread = threading.Thread(
                target=self._run_process,
                args=(
                    run_id,
                    cmd,
                    bool(install_deps),
                    had_torch_before,
                    prepare_isolated_env,
                    normalized_profile,
                    bool(use_china_mirror),
                    normalized_hf,
                    normalized_pypi,
                ),
                daemon=True,
                name=f"bdf-studio-bootstrap-{run_id}",
            )
            self._thread = thread
            try:
                thread.start()
                started_snapshot = self._build_status_payload_locked(env_info, redact)
            except Exception as exc:
                self._thread = None
                self._status = "failed"
                self._finished_at = time.time()
                self._error = _sanitize_installer_text(str(exc))
                self._stage = "Installer failed to start"
                self._append_log_locked(f"Installer launch error: {exc}")
                start_error = exc

        self._publish(force=True)
        if start_error is not None:
            raise start_error
        return started_snapshot if started_snapshot is not None else self.status_dict()

    def _run_process(
        self,
        run_id: str,
        cmd: list[str],
        install_deps: bool,
        had_torch_before: bool,
        prepare_isolated_env: bool = False,
        profile: str = "vocal",
        use_china_mirror: bool = False,
        hf_endpoint: str = "",
        pypi_mirror: str = "",
    ) -> None:
        if prepare_isolated_env:
            with self._lock:
                if self._id != run_id or self._cancel_requested:
                    return
                self._stage = "Preparing isolated Python environment..."
            self._publish(force=True)
            try:
                isolated_py = ensure_engine_python_env(data_dir=self.data_dir)
                cmd = self._default_command(
                    profile=profile,
                    use_china_mirror=use_china_mirror,
                    install_deps=install_deps,
                    hf_endpoint=hf_endpoint,
                    pypi_mirror=pypi_mirror,
                    target_python=str(isolated_py),
                )
            except Exception as exc:
                with self._lock:
                    if self._id == run_id:
                        self._status = "failed"
                        self._finished_at = time.time()
                        self._error = _sanitize_installer_text(str(exc))
                        self._stage = "Failed to prepare Python environment"
                        self._append_log_locked(f"Isolated Python environment setup failed: {exc}")
                self._publish(force=True)
                return

            with self._lock:
                if self._id != run_id or self._cancel_requested:
                    return

        env = (
            engine_subprocess_env(include_cache_dirs=True, data_dir=self.data_dir)
            if is_bundled_runtime() and profile in {"vocal", "full"}
            else utf8_subprocess_env()
        )
        env["PYTHONUNBUFFERED"] = "1"
        for idx, item in enumerate(cmd):
            if str(item) == "--hf-endpoint" and idx + 1 < len(cmd):
                env["HF_ENDPOINT"] = str(cmd[idx + 1])
                break
        try:
            proc = subprocess.Popen(
                [str(item) for item in cmd],
                cwd=self.repo_root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **popen_kwargs(),
            )
        except Exception as exc:
            with self._lock:
                if self._id == run_id:
                    self._status = "failed"
                    self._finished_at = time.time()
                    self._error = _sanitize_installer_text(str(exc))
                    self._stage = "Installer failed to start"
                    self._append_log_locked(f"Installer launch error: {exc}")
            self._publish(force=True)
            return

        with self._lock:
            is_stale = self._id != run_id
            if not is_stale:
                self._process = proc
            cancel_now = is_stale or self._cancel_requested

        if cancel_now:
            self._terminate_process(proc)
            if is_stale:
                self._close_process_pipes(proc)
                return

        if proc.stdout is not None:
            try:
                for line in proc.stdout:
                    with self._lock:
                        if self._id == run_id:
                            self._append_log_locked(line)
                    self._publish(force=False)
            finally:
                try:
                    proc.stdout.close()
                except OSError:
                    pass

        returncode = proc.wait()
        ort_warning = ""
        if returncode == 0:
            invalidate_engine_env_cache()
            if is_bundled_runtime():
                get_engine_settings(self.data_dir)
            if install_deps and find_nvidia_smi() is not None:
                ort_warning = self._probe_ort_gpu_warning()
            if self._on_completed is not None:
                try:
                    self._on_completed()
                except Exception:
                    pass
        with self._lock:
            if self._id != run_id:
                return
            self._process = None
            self._exit_code = returncode
            self._finished_at = time.time()
            if self._cancel_requested:
                self._status = "cancelled"
                self._stage = "Installation cancelled"
                self._error = None
            elif returncode == 0:
                self._status = "completed"
                self._progress = 1.0
                self._stage = "Installation complete"
                self._error = None
                self._restart_recommended = bool(
                    self._profile == "directml"
                    or (not is_bundled_runtime() and install_deps and not had_torch_before)
                )
                if ort_warning:
                    self._append_log_locked(ort_warning)
            else:
                self._status = "failed"
                self._stage = f"Installer exited with code {returncode}"
                tail = [line.strip() for line in self._logs[-6:] if line.strip()]
                self._error = _sanitize_installer_text(tail[-1]) if tail else f"Installer failed with exit code {returncode}"
        self._publish(force=True)

    def _probe_ort_gpu_warning(self) -> str:
        try:
            info = probe_engine_env(force=True, data_dir=self.data_dir).get("onnxruntime") or {}
        except Exception:
            return ""
        providers = list(info.get("providers") or [])
        if (info.get("has_cpu_dist") and info.get("has_gpu_dist")) or "CUDAExecutionProvider" not in providers:
            return (
                "Warning: CPU onnxruntime is active or shadowing onnxruntime-gpu on this NVIDIA host; "
                "run `python scripts/bootstrap_models.py --ensure-ort-gpu` to restore CUDAExecutionProvider."
            )
        return ""

    @staticmethod
    def _terminate_process(proc: subprocess.Popen[str]) -> None:
        terminate_process_tree(proc)

    @staticmethod
    def _close_process_pipes(proc: subprocess.Popen[str] | None) -> None:
        if proc is None:
            return
        for stream_name in ("stdin", "stdout", "stderr"):
            stream = getattr(proc, stream_name, None)
            if stream is None:
                continue
            try:
                stream.close()
            except Exception:
                pass

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            if self._status != "running":
                return self.status_dict()
            self._cancel_requested = True
            self._stage = "Cancelling installer..."
            proc = self._process
            thread = self._thread

        self._publish(force=True)
        if proc is not None:
            self._terminate_process(proc)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=6.0)
            if thread.is_alive():
                with self._lock:
                    late_proc = self._process
                if late_proc is not None and late_proc is not proc:
                    self._terminate_process(late_proc)
                    thread.join(timeout=4.0)
        with self._lock:
            still_alive = thread is not None and thread is not threading.current_thread() and thread.is_alive()
            if self._status == "running":
                late_proc = self._process
                if late_proc is not None and late_proc is not proc:
                    self._terminate_process(late_proc)
                # Close inherited pipe handles even if a lingering descendant kept the reader
                # thread blocked; the manager must not stay permanently locked in "running".
                self._close_process_pipes(late_proc if late_proc is not None else proc)
                self._status = "cancelled"
                self._finished_at = time.time()
                self._stage = "Installation cancelled"
                self._process = None
                if still_alive:
                    # Detach the stale reader thread so a subsequent start() is allowed; the
                    # old _run_process exits on its own and is fenced by the run_id check.
                    self._thread = None
        self._publish(force=True)
        return self.status_dict()
