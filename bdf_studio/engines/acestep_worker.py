"""Persistent resident GPU worker and host lifecycle manager for ACE-Step 1.5."""
from __future__ import annotations

import atexit
import gc
import json
import logging
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from bdf_studio.core.desktop_logging import redact_log_text
from bdf_studio.core.gpu_detection import (
    apply_rocm_subprocess_env,
    ensure_windows_rocm_distributed_shim,
    is_torch_rocm_runtime,
)
from bdf_studio.core.platform_utils import (
    configure_torch_compile_cache,
    env_get,
    is_windows,
    sanitize_windows_verbatim_runtime_paths,
    strip_windows_verbatim_prefix,
    utf8_subprocess_env,
)

from ._acestep_runner import (
    build_generation_config,
    build_generation_params,
    enforce_handler_dtype,
    resolve_model_config_path,
)
from .base import EngineUnavailable
from .downloader import ensure_huggingface_hub_compat
from .processes import CancellationToken, JobCancelled, popen_kwargs, terminate_process_tree

sanitize_windows_verbatim_runtime_paths()

logger = logging.getLogger(__name__)

DEFAULT_ACESTEP_IDLE_TIMEOUT_S = 300.0
DEFAULT_ACESTEP_REQUEST_TIMEOUT_S = 900.0
POST_REQUEST_GRACE_S = 30.0
ACESTEP_WORKER_BACKEND_ENV = "BDF_STUDIO_ACESTEP_WORKER_BACKEND"
ACESTEP_PRECISION_ENV = "BDF_STUDIO_ACESTEP_PRECISION"
ACESTEP_COMPILE_ENV = "BDF_STUDIO_ACESTEP_COMPILE"
ACESTEP_MOCK_DELAY_ENV = "BDF_STUDIO_ACESTEP_MOCK_DELAY_S"
ACESTEP_MOCK_FORCE_NAN_ENV = "BDF_STUDIO_ACESTEP_MOCK_NAN_ONCE"


class AceStepWorkerProtocolError(RuntimeError):
    """Raised when the resident ACE-Step worker crashes or cannot handle the protocol."""


class _ProtocolFallbackError(RuntimeError):
    """Raised when the real worker cannot import or invoke upstream entrypoints."""


def _emit_protocol(stream, payload: dict[str, Any]) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def _release_torch_cache() -> None:
    gc.collect()
    try:
        import torch  # type: ignore

        if torch.cuda.is_available() and torch.cuda.is_initialized():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass


def _probe_cuda_sm_major(device: str) -> tuple[bool, int | None]:
    if device not in {"auto", "cuda"}:
        return False, None
    try:
        import torch  # type: ignore

        if not torch.cuda.is_available():
            return False, None
        cap = torch.cuda.get_device_capability(0)
        major = int(cap[0])
        if is_torch_rocm_runtime():
            return True, major if major >= 11 else 7
        return True, major
    except Exception:
        return False, None


def _configure_acestep_torch_runtime(device: str) -> dict[str, Any]:
    """Enable lossless TensorCore TF32 / cuDNN tuning on NVIDIA, or fast MIOpen mode on ROCm."""
    cuda_ok, sm_major = _probe_cuda_sm_major(device)
    rocm = is_torch_rocm_runtime()
    state: dict[str, Any] = {"cuda": cuda_ok, "rocm": rocm, "sm_major": sm_major, "tf32": False, "cudnn_benchmark": False}
    if not cuda_ok:
        return state
    if rocm:
        os.environ.setdefault("MIOPEN_FIND_MODE", "FAST")
        return state
    try:
        import torch  # type: ignore

        if hasattr(torch.backends, "cudnn") and hasattr(torch.backends.cudnn, "benchmark"):
            torch.backends.cudnn.benchmark = True
            state["cudnn_benchmark"] = True
        if sm_major is not None and sm_major >= 8:
            if hasattr(torch.backends, "cuda") and hasattr(torch.backends.cuda, "matmul"):
                torch.backends.cuda.matmul.allow_tf32 = True
            if hasattr(torch.backends, "cudnn"):
                torch.backends.cudnn.allow_tf32 = True
            if hasattr(torch, "set_float32_matmul_precision"):
                torch.set_float32_matmul_precision("high")
            state["tf32"] = True
    except Exception:
        pass
    return state


def resolve_acestep_precision(
    device: str,
    raw_precision: str | None = None,
    *,
    is_cuda_available: bool | None = None,
    sm_major: int | None = None,
) -> tuple[str | None, str]:
    """Resolve an ACE-Step dtype policy without enabling unsafe precision on CPU or pre-Ampere GPUs."""
    norm_device = str(device or "").strip().lower()
    if norm_device == "cpu":
        return "float32", "fp32"

    raw = str(raw_precision if raw_precision is not None else env_get(ACESTEP_PRECISION_ENV, "auto") or "auto").strip().lower()
    if raw in {"fp32", "float32"}:
        return "float32", "fp32"

    if is_cuda_available is None or sm_major is None:
        probed_ok, probed_major = _probe_cuda_sm_major(device)
        if is_cuda_available is None:
            is_cuda_available = probed_ok
        if sm_major is None:
            sm_major = probed_major

    if not is_cuda_available:
        return "float32", "fp32"
    if raw in {"fp16", "float16"}:
        return "float16", "fp16"
    if raw in {"bf16", "bfloat16"}:
        if sm_major is not None and sm_major < 8:
            return "float32", "fp32"
        return "bfloat16", "bf16"

    env_dtype = str(os.environ.get("ACESTEP_DTYPE") or "").strip().lower()
    if env_dtype in {"float32", "float16", "bfloat16"}:
        if env_dtype == "bfloat16" and sm_major is not None and sm_major < 8:
            return "float32", "fp32"
        short = {"float32": "fp32", "float16": "fp16", "bfloat16": "bf16"}[env_dtype]
        return env_dtype, short
    if sm_major is not None and sm_major < 8:
        return "float32", "fp32"
    return None, "auto"


_NAN_OVERFLOW_RE = re.compile(
    r"\b(?:nan|nans|inf|infs|infinity|overflow|overflowed|non[-_\s]?finite|probability tensor contains either)\b",
    re.IGNORECASE,
)


def _looks_like_nan_or_overflow_error(message: str) -> bool:
    return bool(_NAN_OVERFLOW_RE.search(str(message or "")))


def _audio_file_is_finite(path: Path) -> bool:
    try:
        data, _ = sf.read(str(path), always_2d=True)
    except Exception:
        return False
    return bool(data.size > 0 and np.isfinite(data).all())


def _audio_file_is_non_silent(path: Path, *, threshold: float = 1e-6) -> bool:
    try:
        data, _ = sf.read(str(path), always_2d=True)
    except Exception:
        return False
    if data.size == 0 or not np.isfinite(data).all():
        return False
    return float(np.max(np.abs(data))) > threshold


def _offload_mode_label(offload_to_cpu: bool, offload_dit_to_cpu: bool) -> str:
    if not offload_to_cpu and not offload_dit_to_cpu:
        return "none"
    if offload_to_cpu and not offload_dit_to_cpu:
        return "hybrid"
    return "full"


def _mock_generate(payload: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    delay = float(env_get(ACESTEP_MOCK_DELAY_ENV, "0") or 0.0)
    if delay > 0.0:
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    cfg = dict(payload.get("config") or {})
    task_type = str(cfg.get("task_type") or "text2music")
    model_config = str(cfg.get("config_path") or ("acestep-v15-base" if task_type in {"lego", "extract", "complete"} else "acestep-v15-turbo"))
    device = str(cfg.get("device") or "cpu")
    precision = str(env_get(ACESTEP_PRECISION_ENV, "auto") or "auto").strip().lower() or "auto"
    key = (model_config, device, precision)
    warm_hit = cache.get("key") == key and cache.get("handler") is not None
    load_t0 = time.perf_counter()
    if not warm_hit:
        cache["key"] = key
        cache["handler"] = f"mock-acestep-{model_config}"
    load_ms = 0.0 if warm_hit else round((time.perf_counter() - load_t0) * 1000.0 + 0.5, 2)

    gen_t0 = time.perf_counter()
    precision_fallback = ""
    if env_get(ACESTEP_MOCK_FORCE_NAN_ENV, "") == "1" and not cache.get("_nan_triggered"):
        cache["_nan_triggered"] = True
        precision = "fp32"
        precision_fallback = "float32"
        cache["key"] = (model_config, device, "fp32")

    save_dir = Path(str(cfg["save_dir"]))
    save_dir.mkdir(parents=True, exist_ok=True)
    generated = save_dir / "generated.wav"
    sr = 48000
    dur_s = float(cfg.get("duration") or 0.0)
    if dur_s <= 0.0 and cfg.get("src_audio"):
        try:
            info = sf.info(str(cfg["src_audio"]))
            dur_s = max(0.5, info.frames / float(info.samplerate))
        except Exception:
            dur_s = 2.0
    if dur_s <= 0.0:
        dur_s = 2.0
    dur_s = min(dur_s, 10.0)
    frames = max(480, int(round(dur_s * sr)))
    t = np.arange(frames, dtype=np.float32) / float(sr)
    wave = (0.16 * np.sin(2.0 * math.pi * 220.0 * t)).astype(np.float32)
    stereo = np.stack([wave, wave], axis=1)
    sf.write(str(generated), stereo, sr, subtype="PCM_24")
    generate_ms = round((time.perf_counter() - gen_t0) * 1000.0, 2)
    offload_mode = _offload_mode_label(
        bool(cfg.get("offload_to_cpu", True)),
        bool(cfg.get("offload_dit_to_cpu", True)),
    )
    return {
        "ok": True,
        "output_path": str(generated),
        "output_paths": [str(generated)],
        "warm_hit": warm_hit,
        "model_config": model_config,
        "precision": precision,
        "precision_fallback": precision_fallback,
        "offload_mode": offload_mode,
        "stage_timings_ms": {"load_ms": load_ms, "generate_ms": generate_ms},
        "pid": os.getpid(),
    }


def _ensure_real_handler(cfg: dict[str, Any], cache: dict[str, Any]):
    ensure_huggingface_hub_compat()
    ensure_windows_rocm_distributed_shim()
    try:
        from acestep.constants import TASK_INSTRUCTIONS
        from acestep.handler import AceStepHandler
        from acestep.inference import GenerationConfig, GenerationParams, generate_music
    except (ImportError, AttributeError) as exc:
        raise _ProtocolFallbackError(f"incompatible upstream acestep entrypoint: {exc}") from exc

    task_type = str(cfg.get("task_type") or "text2music")
    device = str(cfg.get("device") or "auto")
    offload_to_cpu = bool(cfg.get("offload_to_cpu", True))
    offload_dit_to_cpu = bool(cfg.get("offload_dit_to_cpu", True))
    compile_model = str(env_get(ACESTEP_COMPILE_ENV, "0") or "0").strip().lower() in {"1", "true", "yes", "on"}
    if is_windows() and is_torch_rocm_runtime():
        compile_model = False
    cuda_ok, sm_major = _probe_cuda_sm_major(device)
    forced_dtype, precision_label = resolve_acestep_precision(
        device,
        cfg.get("precision"),
        is_cuda_available=cuda_ok,
        sm_major=sm_major,
    )
    requested_cfg = cfg.get("config_path")

    probe_handler = cache.get("probe_handler")
    if probe_handler is None:
        probe_handler = AceStepHandler()
        cache["probe_handler"] = probe_handler
    available = list(probe_handler.get_available_acestep_v15_models() or [])
    model_config = resolve_model_config_path(task_type, available, requested_cfg)

    requested_precision_label = precision_label
    fallback_key = (model_config, device, requested_precision_label)
    if precision_label != "fp32" and fallback_key in cache.get("fallback_fp32_keys", ()):
        forced_dtype = "float32"
        precision_label = "fp32"
        if fallback_key in cache.get("fallback_offload_keys", ()):
            offload_to_cpu = True
            offload_dit_to_cpu = True

    key = (model_config, device, offload_to_cpu, offload_dit_to_cpu, precision_label, compile_model)
    offload_mode = _offload_mode_label(offload_to_cpu, offload_dit_to_cpu)
    warm_hit = cache.get("key") == key and cache.get("handler") is not None
    load_t0 = time.perf_counter()
    if not warm_hit:
        cache["handler"] = None
        cache["key"] = None
        cache["model_config"] = None
        cache["offload_mode"] = None
        cache["forced_dtype"] = None
        cache["precision_label"] = "auto"
        _release_torch_cache()
        _configure_acestep_torch_runtime(device)
        if compile_model:
            configure_torch_compile_cache("torchinductor")
        dit_handler = AceStepHandler()
        if forced_dtype:
            os.environ["ACESTEP_DTYPE"] = forced_dtype
        else:
            os.environ.pop("ACESTEP_DTYPE", None)
        enforce_handler_dtype(dit_handler, forced_dtype, cast_modules=False)
        if cfg.get("use_flash_attention") is not None:
            use_flash_attention = bool(cfg["use_flash_attention"])
        elif is_windows() and is_torch_rocm_runtime():
            use_flash_attention = False
        else:
            try:
                use_flash_attention = bool(dit_handler.is_flash_attention_available(device))
            except Exception:
                use_flash_attention = False
        init_result = dit_handler.initialize_service(
            project_root=str(cfg.get("project_root") or os.getcwd()),
            config_path=model_config,
            device=device,
            use_flash_attention=use_flash_attention,
            compile_model=compile_model,
            offload_to_cpu=offload_to_cpu,
            offload_dit_to_cpu=offload_dit_to_cpu,
        )
        if isinstance(init_result, tuple) and len(init_result) >= 2 and not init_result[1]:
            raise RuntimeError(f"ACE-Step initialization failed: {init_result[0]}")
        enforce_handler_dtype(dit_handler, forced_dtype, cast_modules=True)
        cache.update({
            "key": key,
            "handler": dit_handler,
            "model_config": model_config,
            "forced_dtype": forced_dtype,
            "precision_label": precision_label,
            "offload_mode": offload_mode,
        })
        load_ms = round((time.perf_counter() - load_t0) * 1000.0, 2)
    else:
        load_ms = 0.0
        _configure_acestep_torch_runtime(device)

    return (
        cache["handler"],
        TASK_INSTRUCTIONS,
        GenerationConfig,
        GenerationParams,
        generate_music,
        warm_hit,
        model_config,
        load_ms,
        cache.get("forced_dtype"),
        str(cache.get("precision_label") or precision_label),
        str(cache.get("offload_mode") or offload_mode),
        key,
        fallback_key,
    )


def _extract_audio_paths(result: Any) -> list[str]:
    paths: list[str] = []
    for audio in getattr(result, "audios", None) or []:
        path = audio.get("path") if isinstance(audio, dict) else getattr(audio, "path", None)
        if path:
            paths.append(str(path))
    return paths


def _run_real_generate(payload: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    cfg = dict(payload.get("config") or {})
    (
        dit_handler,
        task_instructions,
        gen_config_cls,
        params_cls,
        generate_music,
        warm_hit,
        model_config,
        load_ms,
        forced_dtype,
        precision_label,
        offload_mode,
        key,
        fallback_key,
    ) = _ensure_real_handler(cfg, cache)

    try:
        import torch  # type: ignore

        infer_ctx = torch.inference_mode() if hasattr(torch, "inference_mode") else nullcontext()
    except Exception:
        infer_ctx = nullcontext()

    save_dir = str(cfg["save_dir"])
    params = build_generation_params(cfg, params_cls, task_instructions)
    gen_config = build_generation_config(cfg, gen_config_cls)
    precision_fallback = ""
    gen_t0 = time.perf_counter()

    with infer_ctx:
        result = generate_music(dit_handler, None, params, gen_config, save_dir=save_dir)
    error_msg = str(
        getattr(result, "error", None)
        or getattr(result, "status_message", None)
        or "ACE-Step generation failed"
    )
    audio_paths = _extract_audio_paths(result) if getattr(result, "success", False) else []
    non_finite_output = bool(audio_paths and not _audio_file_is_finite(Path(audio_paths[0])))
    silent_output = bool(audio_paths and not non_finite_output and not _audio_file_is_non_silent(Path(audio_paths[0])))
    nan_error = (not getattr(result, "success", False)) and _looks_like_nan_or_overflow_error(error_msg)

    if (nan_error or non_finite_output or silent_output) and forced_dtype != "float32":
        # Re-evaluate CPU offload before switching to FP32 so 12GB-class GPUs do not
        # hit a deterministic CUDA OOM loop when FP32 doubles model memory (ENG-C-01).
        needs_offload_reinit = not (
            bool(cfg.get("offload_to_cpu", True)) and bool(cfg.get("offload_dit_to_cpu", True))
        )
        cache.setdefault("fallback_fp32_keys", set()).add(fallback_key)
        precision_label = "fp32"
        precision_fallback = "float32"

        def _reinit_fp32_with_offload():
            cache.setdefault("fallback_offload_keys", set()).add(fallback_key)
            cache["handler"] = None
            cache["key"] = None
            _release_torch_cache()
            fp32_cfg = dict(cfg)
            fp32_cfg["precision"] = "fp32"
            fp32_cfg["offload_to_cpu"] = True
            fp32_cfg["offload_dit_to_cpu"] = True
            return _ensure_real_handler(fp32_cfg, cache)

        if needs_offload_reinit:
            (
                dit_handler,
                task_instructions,
                gen_config_cls,
                params_cls,
                generate_music,
                _fp32_warm_hit,
                model_config,
                fp32_load_ms,
                forced_dtype,
                precision_label,
                offload_mode,
                key,
                fallback_key,
            ) = _reinit_fp32_with_offload()
            load_ms = round(load_ms + fp32_load_ms, 2)
        else:
            _release_torch_cache()
            try:
                enforce_handler_dtype(dit_handler, "float32", cast_modules=True)
                cache["forced_dtype"] = "float32"
                cache["precision_label"] = "fp32"
                cache["key"] = (key[0], key[1], key[2], key[3], "fp32", key[5])
            except RuntimeError as cast_exc:
                if "out of memory" in str(cast_exc).lower():
                    (
                        dit_handler,
                        task_instructions,
                        gen_config_cls,
                        params_cls,
                        generate_music,
                        _fp32_warm_hit,
                        model_config,
                        fp32_load_ms,
                        forced_dtype,
                        precision_label,
                        offload_mode,
                        key,
                        fallback_key,
                    ) = _reinit_fp32_with_offload()
                    load_ms = round(load_ms + fp32_load_ms, 2)
                else:
                    raise

        try:
            with infer_ctx:
                result = generate_music(dit_handler, None, params, gen_config, save_dir=save_dir)
        except RuntimeError as retry_exc:
            if "out of memory" in str(retry_exc).lower() and not needs_offload_reinit:
                (
                    dit_handler,
                    task_instructions,
                    gen_config_cls,
                    params_cls,
                    generate_music,
                    _fp32_warm_hit,
                    model_config,
                    fp32_load_ms,
                    forced_dtype,
                    precision_label,
                    offload_mode,
                    key,
                    fallback_key,
                ) = _reinit_fp32_with_offload()
                load_ms = round(load_ms + fp32_load_ms, 2)
                with infer_ctx:
                    result = generate_music(dit_handler, None, params, gen_config, save_dir=save_dir)
            else:
                # Avoid leaving a poisoned sticky FP32 cache entry on unrecoverable failure.
                cache.get("fallback_fp32_keys", set()).discard(fallback_key)
                raise
        audio_paths = _extract_audio_paths(result) if getattr(result, "success", False) else []
        error_msg = str(
            getattr(result, "error", None)
            or getattr(result, "status_message", None)
            or "ACE-Step generation failed"
        )

    if not getattr(result, "success", False):
        raise RuntimeError(error_msg)
    if not audio_paths or not Path(audio_paths[0]).exists():
        raise RuntimeError("ACE-Step generation succeeded without producing audio files")
    if not _audio_file_is_finite(Path(audio_paths[0])):
        raise RuntimeError("ACE-Step generated non-finite audio samples")
    if not _audio_file_is_non_silent(Path(audio_paths[0])):
        raise RuntimeError("ACE-Step generated silent audio samples")

    generate_ms = round((time.perf_counter() - gen_t0) * 1000.0, 2)
    return {
        "ok": True,
        "output_path": audio_paths[0],
        "output_paths": audio_paths,
        "warm_hit": warm_hit,
        "model_config": model_config,
        "precision": precision_label,
        "precision_fallback": precision_fallback,
        "offload_mode": offload_mode,
        "stage_timings_ms": {"load_ms": load_ms, "generate_ms": generate_ms},
        "pid": os.getpid(),
    }


def _worker_main() -> int:
    sanitize_windows_verbatim_runtime_paths()
    ensure_huggingface_hub_compat()
    protocol_out = sys.stdout
    sys.stdout = sys.stderr
    backend = (env_get(ACESTEP_WORKER_BACKEND_ENV, "real") or "real").strip().lower() or "real"
    cache: dict[str, Any] = {
        "key": None,
        "handler": None,
        "probe_handler": None,
        "model_config": None,
        "forced_dtype": None,
        "precision_label": "auto",
    }

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError("worker request must be a JSON object")
            op = str(payload.get("op") or "").strip()
            if op == "ping":
                _emit_protocol(
                    protocol_out,
                    {
                        "ok": True,
                        "op": "ping",
                        "pid": os.getpid(),
                        "model_config": cache.get("model_config"),
                    },
                )
                continue
            if op == "shutdown":
                cache["handler"] = None
                cache["probe_handler"] = None
                cache["key"] = None
                cache["model_config"] = None
                _release_torch_cache()
                _emit_protocol(protocol_out, {"ok": True, "op": "shutdown", "pid": os.getpid()})
                break
            if op != "generate":
                raise ValueError(f"unsupported ACE-Step worker op: {op!r}")
            if backend == "mock":
                reply = _mock_generate(payload, cache)
            else:
                reply = _run_real_generate(payload, cache)
            _emit_protocol(protocol_out, reply)
        except _ProtocolFallbackError as exc:
            cache["handler"] = None
            cache["key"] = None
            cache["model_config"] = None
            cache["offload_mode"] = None
            cache["forced_dtype"] = None
            cache["precision_label"] = "auto"
            _release_torch_cache()
            _emit_protocol(protocol_out, {"ok": False, "error": str(exc), "protocol_fallback": True})
        except Exception as exc:
            cache["handler"] = None
            cache["key"] = None
            cache["model_config"] = None
            cache["offload_mode"] = None
            cache["forced_dtype"] = None
            cache["precision_label"] = "auto"
            _release_torch_cache()
            _emit_protocol(protocol_out, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return 0


class AceStepWorkerManager:
    """Host-side lifecycle manager for one persistent resident ACE-Step worker subprocess."""

    def __init__(
        self,
        repo: Path,
        device: str = "auto",
        *,
        idle_timeout_s: float | None = None,
        on_start: Callable[[], None] | None = None,
    ):
        self.repo = Path(repo).resolve()
        self.device = device
        self._on_start = on_start
        if idle_timeout_s is None:
            raw_idle = env_get("BDF_STUDIO_ACESTEP_IDLE_TIMEOUT_S")
            if raw_idle is not None and raw_idle.strip():
                try:
                    parsed = float(raw_idle.strip())
                    self.idle_timeout_s = parsed if math.isfinite(parsed) else DEFAULT_ACESTEP_IDLE_TIMEOUT_S
                except ValueError:
                    self.idle_timeout_s = DEFAULT_ACESTEP_IDLE_TIMEOUT_S
            else:
                self.idle_timeout_s = DEFAULT_ACESTEP_IDLE_TIMEOUT_S
        else:
            parsed = float(idle_timeout_s)
            if not math.isfinite(parsed):
                raise ValueError("idle_timeout_s must be finite")
            self.idle_timeout_s = parsed
        self._state_lock = threading.RLock()
        self._request_lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._model_config: str | None = None
        self._renders_completed: int = 0
        self._warm_hits: int = 0
        self._last_used_at: float | None = None
        self._last_precision: str = "auto"
        self._last_precision_fallback: str = ""
        self._last_offload_mode: str | None = None
        self._last_stage_timings_ms: dict[str, float] = {}
        self._idle_timer: threading.Timer | None = None
        self._idle_generation: int = 0
        self._in_flight: int = 0
        self._stderr_tail: deque[str] = deque(maxlen=200)
        self._stderr_thread: threading.Thread | None = None

        self_ref = weakref.ref(self)
        atexit.register(lambda ref=self_ref: (mgr := ref()) is not None and mgr.unload())

    def is_alive(self) -> bool:
        with self._state_lock:
            return self._proc is not None and self._proc.poll() is None

    def _cancel_idle_timer_locked(self) -> None:
        self._idle_generation += 1
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _schedule_idle_timer_locked(self, delay_s: float | None = None) -> None:
        self._cancel_idle_timer_locked()
        if self.idle_timeout_s <= 0:
            return
        gen = self._idle_generation
        timer = threading.Timer(self.idle_timeout_s if delay_s is None else delay_s, self._on_idle_timeout, args=(gen,))
        timer.daemon = True
        timer.start()
        self._idle_timer = timer

    def _on_idle_timeout(self, expected_gen: int) -> None:
        if not self._request_lock.acquire(blocking=False):
            return
        try:
            with self._state_lock:
                if self._in_flight > 0 or expected_gen != self._idle_generation:
                    return
            self._unload_locked()
        finally:
            self._request_lock.release()

    def _spawn_locked(self) -> subprocess.Popen:
        if self._on_start is not None:
            self._on_start()
        app_root = strip_windows_verbatim_prefix(str(Path(__file__).resolve().parents[2]))
        compat_site = strip_windows_verbatim_prefix(str(Path(__file__).resolve().parents[1] / "_hf_compat_site"))
        clean_repo = strip_windows_verbatim_prefix(str(self.repo.resolve()))
        env = utf8_subprocess_env()
        extra_paths = [clean_repo, compat_site, app_root]
        existing = env.get("PYTHONPATH", "")
        if existing:
            extra_paths.extend(strip_windows_verbatim_prefix(part) for part in existing.split(os.pathsep) if part)
        env["PYTHONPATH"] = os.pathsep.join(extra_paths)
        apply_rocm_subprocess_env(env)

        cmd = [strip_windows_verbatim_prefix(sys.executable), "-m", "bdf_studio.engines.acestep_worker"]
        cwd = clean_repo if self.repo.is_dir() else None
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs(),
        )
        self._proc = proc
        self._model_config = None
        self._last_offload_mode = None
        tail: deque[str] = deque(maxlen=200)
        self._stderr_tail = tail
        self._stderr_thread = self._start_stderr_reader(proc, tail)
        return proc

    @staticmethod
    def _start_stderr_reader(proc: subprocess.Popen, tail: deque[str]) -> threading.Thread | None:
        if proc.stderr is None:
            return None

        def _consume() -> None:
            try:
                assert proc.stderr is not None
                for line in proc.stderr:
                    tail.append(line.rstrip("\r\n"))
            except Exception:
                pass

        thread = threading.Thread(target=_consume, daemon=True)
        thread.start()
        return thread

    def _ensure_process(self) -> subprocess.Popen:
        with self._state_lock:
            self._cancel_idle_timer_locked()
            if self._proc is None or self._proc.poll() is not None:
                if self._proc is not None:
                    self._close_process_pipes(self._proc)
                    self._proc = None
                return self._spawn_locked()
            return self._proc

    def request(
        self,
        payload: dict[str, Any],
        *,
        cancellation: CancellationToken | None = None,
        timeout_s: float = DEFAULT_ACESTEP_REQUEST_TIMEOUT_S,
    ) -> dict[str, Any]:
        timeout_val = float(timeout_s)
        if not math.isfinite(timeout_val) or timeout_val <= 0.0:
            raise ValueError("timeout_s must be a finite positive number")
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("ACE-Step worker render cancelled")

        line_text = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._request_lock:
            with self._state_lock:
                self._in_flight += 1
            try:
                proc = self._ensure_process()
                if proc.stdin is None or proc.stdout is None:
                    self._unload_locked()
                    raise AceStepWorkerProtocolError("ACE-Step worker pipes are unavailable")

                result_queue: queue.Queue[tuple[str | None, BaseException | None]] = queue.Queue(maxsize=1)

                def _read_reply() -> None:
                    try:
                        assert proc.stdout is not None
                        reply_line = proc.stdout.readline()
                        result_queue.put((reply_line, None))
                    except BaseException as exc:
                        result_queue.put((None, exc))

                try:
                    proc.stdin.write(line_text)
                    proc.stdin.flush()
                except Exception as exc:
                    self._unload_locked()
                    raise AceStepWorkerProtocolError(f"failed writing request to ACE-Step worker: {exc}") from exc
                except BaseException:
                    self._kill_for_cancellation(proc)
                    raise

                reader = threading.Thread(target=_read_reply, daemon=True)
                try:
                    reader.start()

                    deadline = time.monotonic() + timeout_val
                    raw_reply: str | None = None
                    while True:
                        if cancellation is not None and cancellation.cancelled:
                            self._kill_for_cancellation(proc)
                            raise JobCancelled("ACE-Step worker render cancelled")
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            self._kill_for_cancellation(proc)
                            raise AceStepWorkerProtocolError(f"ACE-Step worker timed out after {timeout_val:.0f}s")
                        try:
                            reply_line, read_exc = result_queue.get(timeout=min(0.05, remaining))
                            if read_exc is not None:
                                self._unload_locked()
                                raise AceStepWorkerProtocolError(f"ACE-Step worker read failed: {read_exc}") from read_exc
                            raw_reply = reply_line
                            break
                        except queue.Empty:
                            if proc.poll() is not None and result_queue.empty():
                                try:
                                    reply_line, _ = result_queue.get(timeout=0.1)
                                    raw_reply = reply_line
                                    break
                                except queue.Empty:
                                    raw_reply = ""
                                    break
                except (JobCancelled, AceStepWorkerProtocolError):
                    raise
                except BaseException:
                    self._kill_for_cancellation(proc)
                    raise

                if not raw_reply or not raw_reply.strip():
                    stderr_tail = self._drain_stderr_tail(proc)
                    self._unload_locked()
                    raise AceStepWorkerProtocolError(f"ACE-Step worker exited unexpectedly: {stderr_tail}")

                try:
                    response = json.loads(raw_reply)
                except ValueError as exc:
                    stderr_tail = self._drain_stderr_tail(proc)
                    self._unload_locked()
                    raise AceStepWorkerProtocolError(f"ACE-Step worker returned malformed JSON: {exc}; {stderr_tail}") from exc

                if not isinstance(response, dict):
                    self._unload_locked()
                    raise AceStepWorkerProtocolError("ACE-Step worker returned non-object response")

                if not response.get("ok"):
                    if response.get("protocol_fallback"):
                        self._unload_locked()
                        raise AceStepWorkerProtocolError(
                            str(response.get("error") or "ACE-Step worker protocol fallback requested")
                        )
                    with self._state_lock:
                        self._model_config = None
                        self._last_offload_mode = None
                        self._last_precision = "auto"
                        self._last_precision_fallback = ""
                        self._schedule_idle_timer_locked(delay_s=max(self.idle_timeout_s, POST_REQUEST_GRACE_S))
                    raise EngineUnavailable(str(response.get("error") or "ACE-Step worker inference failed"))

                with self._state_lock:
                    self._renders_completed += 1
                    if response.get("warm_hit"):
                        self._warm_hits += 1
                    self._last_used_at = time.time()
                    if response.get("model_config"):
                        self._model_config = str(response["model_config"])
                    if response.get("precision"):
                        self._last_precision = str(response["precision"])
                    if response.get("offload_mode"):
                        self._last_offload_mode = str(response["offload_mode"])
                    self._last_precision_fallback = str(response.get("precision_fallback") or "")
                    self._last_stage_timings_ms = dict(response.get("stage_timings_ms") or {})
                    self._schedule_idle_timer_locked(delay_s=max(self.idle_timeout_s, POST_REQUEST_GRACE_S))
                return response
            finally:
                with self._state_lock:
                    self._in_flight = max(0, self._in_flight - 1)

    def _drain_stderr_tail(self, proc: subprocess.Popen) -> str:
        thread = self._stderr_thread
        if thread is not None and proc.poll() is not None:
            thread.join(timeout=0.1)
        raw = "\n".join(self._stderr_tail)
        if raw:
            logger.error("ACE-Step worker stderr:\n%s", raw)
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        summary = ""
        for line in reversed(lines):
            if line.startswith(("File ", "Traceback (most recent call last)", "^", "~")):
                continue
            summary = line
            break
        if not summary:
            return "no stderr output"
        sanitized = redact_log_text(summary)
        return sanitized[:360] if len(sanitized) > 360 else sanitized

    @staticmethod
    def _close_process_pipes(proc: subprocess.Popen) -> None:
        for stream_name in ("stdin", "stdout", "stderr"):
            stream = getattr(proc, stream_name, None)
            if stream is None:
                continue
            try:
                stream.close()
            except Exception:
                pass

    def _kill_for_cancellation(self, proc: subprocess.Popen) -> None:
        with self._state_lock:
            self._cancel_idle_timer_locked()
            if self._proc is proc:
                self._proc = None
                self._model_config = None
                self._last_offload_mode = None
        try:
            terminate_process_tree(proc)
        finally:
            self._close_process_pipes(proc)

    def _unload_locked(self) -> bool:
        with self._state_lock:
            self._cancel_idle_timer_locked()
            proc = self._proc
            self._proc = None
            self._model_config = None
            self._last_offload_mode = None
            self._last_precision = "auto"
            self._last_precision_fallback = ""
        if proc is None:
            return False
        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write(json.dumps({"op": "shutdown"}) + "\n")
                    proc.stdin.flush()
                proc.wait(timeout=3.0)
            except Exception:
                pass
        if proc.poll() is None:
            terminate_process_tree(proc)
        self._close_process_pipes(proc)
        return True

    def unload(self) -> bool:
        with self._request_lock:
            return self._unload_locked()

    def finish_activity(self) -> None:
        """Mark host-side output adoption complete and start the normal idle clock."""
        with self._state_lock:
            if self._proc is None or self._proc.poll() is not None:
                return
            self._last_used_at = time.time()
            self._schedule_idle_timer_locked()

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            alive = self._proc is not None and self._proc.poll() is None
            return {
                "alive": alive,
                "pid": self._proc.pid if alive and self._proc is not None else None,
                "model_config": self._model_config if alive else None,
                "renders_completed": self._renders_completed,
                "warm_hits": self._warm_hits,
                "idle_timeout_s": self.idle_timeout_s,
                "last_used_at": self._last_used_at,
                "device": self.device,
                "last_precision": self._last_precision,
                "last_precision_fallback": self._last_precision_fallback,
                "offload_mode": self._last_offload_mode if alive else None,
                "last_stage_timings_ms": dict(self._last_stage_timings_ms),
            }


if __name__ == "__main__":
    raise SystemExit(_worker_main())
