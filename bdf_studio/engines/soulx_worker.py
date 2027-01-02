"""Persistent resident GPU worker and host lifecycle manager for SoulX-Singer."""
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
from types import SimpleNamespace
from typing import Any

import numpy as np
import soundfile as sf

from bdf_studio.core.desktop_logging import redact_log_text
from bdf_studio.core.gpu_detection import apply_rocm_subprocess_env, is_torch_rocm_runtime
from bdf_studio.core.platform_utils import (
    configure_torch_compile_cache,
    env_get,
    is_windows,
    sanitize_windows_verbatim_runtime_paths,
    strip_windows_verbatim_prefix,
)

from .base import EngineUnavailable
from .downloader import ensure_huggingface_hub_compat
from .processes import CancellationToken, JobCancelled, popen_kwargs, terminate_process_tree

sanitize_windows_verbatim_runtime_paths()

logger = logging.getLogger(__name__)

DEFAULT_SOULX_IDLE_TIMEOUT_S = 300.0
DEFAULT_SOULX_REQUEST_TIMEOUT_S = 900.0
# A worker response is not the end of the host render: output adoption/diagnostics can
# still take seconds. If that host work crashes before the engine marks it complete,
# use this bounded grace period rather than either premature eviction or no timeout.
POST_REQUEST_GRACE_S = 30.0
WORKER_BACKEND_ENV = "BDF_STUDIO_SOULX_WORKER_BACKEND"
SOULX_PRECISION_ENV = "BDF_STUDIO_SOULX_PRECISION"
SOULX_COMPILE_ENV = "BDF_STUDIO_SOULX_COMPILE"
MOCK_DELAY_ENV = "BDF_STUDIO_SOULX_MOCK_DELAY_S"
MOCK_FORCE_SILENCE_ENV = "BDF_STUDIO_SOULX_MOCK_SILENCE_ONCE"
_SOULX_FP32_FALLBACK_RE = re.compile(
    r"\b(?:non[-_\s]?finite|silent|nan|nans|inf|infs|infinity|overflow|underflow|instability|fp16|bf16|bfloat16|float16|half|dtype|autocast)\b",
    re.IGNORECASE,
)


class SoulXWorkerProtocolError(RuntimeError):
    """Raised when the resident SoulX worker crashes or cannot handle the protocol."""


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
    if str(device or "").strip().lower() == "cpu":
        return False, None
    from bdf_studio.core.engine_env import is_isolated_engine_python, probe_torch_device_capability

    if is_isolated_engine_python():
        major, is_rocm = probe_torch_device_capability()
        if major is None:
            return False, None
        if is_rocm:
            return True, major if major >= 11 else 7
        return True, major
    try:
        import torch  # type: ignore

        if not torch.cuda.is_available():
            return False, None
        cap = torch.cuda.get_device_capability(0)
        major = int(cap[0])
        if is_torch_rocm_runtime():
            # AMD RDNA3 (gfx11xx, major>=11) and RDNA4 (gfx12xx) support fast native BF16;
            # older ROCm architectures (e.g. RDNA2 gfx10xx) map below 8 so callers keep FP32.
            return True, major if major >= 11 else 7
        return True, major
    except Exception:
        return False, None


def _configure_torch_runtime(device: str) -> dict[str, Any]:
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


def resolve_soulx_precision(
    device: str,
    raw_precision: str | None = None,
    *,
    is_cuda_available: bool | None = None,
    sm_major: int | None = None,
) -> tuple[str, bool]:
    """Resolve SoulX precision policy.

    On Ampere+ CUDA GPUs (SM >= 8.0), ``auto`` selects native ``bf16`` for the
    diffusion backbone while isolating mel, vocoder, and WhisperEncoder in fp32
    with automatic sticky fp32 fallback. Pre-Ampere GPUs (SM < 8.0) and CPU
    stay strictly in ``fp32``.
    """
    raw = str(raw_precision if raw_precision is not None else env_get(SOULX_PRECISION_ENV, "auto") or "auto").strip().lower()
    if raw in {"fp32", "float32"}:
        return "fp32", False
    if is_cuda_available is None or sm_major is None:
        probed_ok, probed_major = _probe_cuda_sm_major(device)
        if is_cuda_available is None:
            is_cuda_available = probed_ok
        if sm_major is None:
            sm_major = probed_major
    if not is_cuda_available or str(device or "").strip().lower() == "cpu":
        return "fp32", False
    if raw in {"", "auto"}:
        if sm_major is not None and sm_major >= 8:
            return "bf16", False
        return "fp32", False
    if raw in {"bf16", "bfloat16"}:
        if sm_major is not None and sm_major < 8:
            return "fp32", False
        return "bf16", False
    if raw in {"fp16", "float16"}:
        return "fp16", True
    return "fp32", False


def _cast_floating_tensors(value: Any, target_dtype: Any) -> Any:
    try:
        import torch  # type: ignore
    except Exception:
        return value
    if isinstance(value, torch.Tensor):
        return value.to(dtype=target_dtype) if value.is_floating_point() and value.dtype != target_dtype else value
    if isinstance(value, tuple):
        return tuple(_cast_floating_tensors(item, target_dtype) for item in value)
    if isinstance(value, list):
        return [_cast_floating_tensors(item, target_dtype) for item in value]
    if isinstance(value, dict):
        return {k: _cast_floating_tensors(v, target_dtype) for k, v in value.items()}
    return value


def _enable_soulx_sdpa_attention(model: Any) -> bool:
    """Switch patched DiffLlama layers from eager to non-causal PyTorch SDPA when available."""
    cfm_decoder = getattr(model, "cfm_decoder", None)
    inner = getattr(cfm_decoder, "model", None)
    diff_est = getattr(inner, "diff_estimator", None)
    layers = getattr(diff_est, "layers", None)
    if not layers:
        return False
    updated = False
    for layer in layers:
        attn = getattr(layer, "self_attn", None)
        if attn is None:
            continue
        cfg = getattr(attn, "config", None)
        if cfg is not None and getattr(cfg, "_attn_implementation", None) == "eager":
            cfg._attn_implementation = "sdpa"
            updated = True
        if hasattr(attn, "is_causal") and getattr(attn, "is_causal", False):
            attn.is_causal = False
            updated = True
    return updated


def _protect_vocoder_fp32(model: Any) -> None:
    """Keep vocoder submodules in fp32 (and guard forward inputs against mixed-precision dtypes)."""
    for attr in ("vocoder", "hifigan", "mel2wav", "decoder_vocoder"):
        sub = getattr(model, attr, None)
        if sub is None:
            continue
        if hasattr(sub, "float"):
            try:
                sub.float()
            except Exception:
                pass
        orig_forward = getattr(sub, "forward", None)
        if callable(orig_forward) and not getattr(sub, "_bdf_fp32_forward_wrapped", False):
            try:
                import torch  # type: ignore

                def _fp32_forward(*args, _orig=orig_forward, **kwargs):
                    ctx = torch.autocast("cuda", enabled=False) if hasattr(torch, "autocast") else nullcontext()
                    with ctx:
                        return _orig(
                            *_cast_floating_tensors(args, torch.float32),
                            **_cast_floating_tensors(kwargs, torch.float32),
                        )

                sub.forward = _fp32_forward
                sub._bdf_fp32_forward_wrapped = True
            except Exception:
                pass


def _configure_soulx_mixed_precision(model: Any, precision: str) -> None:
    """Apply native bf16/fp16 to SoulX diffusion weights while isolating mel, vocoder, and Whisper in fp32."""
    if precision not in {"bf16", "fp16"}:
        return
    try:
        import torch  # type: ignore
    except Exception:
        return

    target_dtype = torch.bfloat16 if precision == "bf16" else torch.float16
    if precision == "bf16":
        for attr in ("note_text_encoder", "note_pitch_encoder", "note_type_encoder", "f0_encoder", "preflow", "cfm_decoder"):
            sub = getattr(model, attr, None)
            if sub is not None and hasattr(sub, "to"):
                try:
                    sub.to(dtype=target_dtype)
                except Exception:
                    pass

    # Keep mel spectrogram extraction and vocoder strictly in FP32.
    mel = getattr(model, "mel", None)
    if mel is not None and hasattr(mel, "float"):
        try:
            mel.float()
        except Exception:
            pass
    _protect_vocoder_fp32(model)

    # Keep SVC WhisperEncoder strictly in FP32 (torchaudio resample + numpy cannot handle bf16),
    # then cast its encoder features to target_dtype for the diffusion backbone.
    whisper_enc = getattr(model, "whisper_encoder", None)
    if whisper_enc is not None:
        w_model = getattr(whisper_enc, "model", None)
        if w_model is not None and hasattr(w_model, "float"):
            try:
                w_model.float()
            except Exception:
                pass
        orig_encode = getattr(whisper_enc, "encode", None)
        if callable(orig_encode) and not getattr(whisper_enc, "_bdf_fp32_encode_wrapped", False):
            def _fp32_encode(wav, sr, _orig=orig_encode, _dt=target_dtype):
                ctx = torch.autocast("cuda", enabled=False) if hasattr(torch, "autocast") else nullcontext()
                with ctx:
                    wav_f32 = wav.float() if isinstance(wav, torch.Tensor) and wav.dtype != torch.float32 else wav
                    feat = _orig(wav_f32, sr)
                return _cast_floating_tensors(feat, _dt)

            whisper_enc.encode = _fp32_encode
            whisper_enc._bdf_fp32_encode_wrapped = True

    if precision == "bf16":
        preflow = getattr(model, "preflow", None)
        if preflow is not None and callable(getattr(preflow, "forward", None)) and not getattr(preflow, "_bdf_bf16_wrapped", False):
            orig_pf = preflow.forward

            def _bf16_preflow(*args, _orig=orig_pf, _dt=target_dtype, **kwargs):
                ctx = torch.autocast("cuda", dtype=_dt) if hasattr(torch, "autocast") else nullcontext()
                with ctx:
                    return _orig(
                        *_cast_floating_tensors(args, _dt),
                        **_cast_floating_tensors(kwargs, _dt),
                    )

            preflow.forward = _bf16_preflow
            preflow._bdf_bf16_wrapped = True

        cfm_decoder = getattr(model, "cfm_decoder", None)
        orig_rev = getattr(cfm_decoder, "reverse_diffusion", None)
        if callable(orig_rev) and not getattr(cfm_decoder, "_bdf_bf16_wrapped", False):
            def _bf16_reverse_diffusion(*args, _orig=orig_rev, _dt=target_dtype, **kwargs):
                ctx = torch.autocast("cuda", dtype=_dt) if hasattr(torch, "autocast") else nullcontext()
                with ctx:
                    out = _orig(
                        *_cast_floating_tensors(args, _dt),
                        **_cast_floating_tensors(kwargs, _dt),
                    )
                return _cast_floating_tensors(out, torch.float32)

            cfm_decoder.reverse_diffusion = _bf16_reverse_diffusion
            cfm_decoder._bdf_bf16_wrapped = True


def _maybe_compile_soulx_model(model: Any) -> Any:
    if str(env_get(SOULX_COMPILE_ENV, "0") or "0").strip().lower() not in {"1", "true", "yes", "on"}:
        return model
    if is_windows() and is_torch_rocm_runtime():
        return model
    try:
        configure_torch_compile_cache()
        import torch  # type: ignore

        if not hasattr(torch, "compile"):
            return model
        # Upstream invokes `model.infer()` rather than `model.forward()`, so compiling
        # the top-level wrapper is a no-op; target the 64-call DiffLlama estimator directly.
        cfm_decoder = getattr(model, "cfm_decoder", None)
        inner = getattr(cfm_decoder, "model", None)
        diff_est = getattr(inner, "diff_estimator", None)
        if diff_est is not None and inner is not None:
            inner.diff_estimator = torch.compile(diff_est, dynamic=True)
            return model
        return torch.compile(model)
    except Exception:
        pass
    return model


def _generated_wav_is_usable(path: Path) -> bool:
    try:
        data, _ = sf.read(str(path), always_2d=True)
    except Exception:
        return False
    if data.size == 0 or not np.isfinite(data).all():
        return False
    return float(np.max(np.abs(data))) >= 1e-4


def _mock_duration_and_pitch(payload: dict[str, Any], op: str) -> tuple[float, int]:
    pitch_shift = int(payload.get("pitch_shift") or 0)
    if op == "render_score":
        target_path = Path(str(payload["target_metadata_path"]))
        meta = json.loads(target_path.read_text(encoding="utf-8"))
        end_ms = 1000
        base_pitch = 60
        if isinstance(meta, list) and meta:
            time_span = meta[-1].get("time") or [0, 1000]
            end_ms = max(100, int(time_span[1]))
            pitches = [int(x) for x in str(meta[0].get("note_pitch") or "").split() if int(x) > 0]
            if pitches:
                base_pitch = pitches[0]
        return end_ms / 1000.0, base_pitch + pitch_shift

    target_wav = Path(str(payload["target_wav_path"]))
    info = sf.info(str(target_wav))
    return max(0.1, info.frames / float(info.samplerate)), 60 + pitch_shift


def _run_mock_op(payload: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    op = str(payload.get("op") or "")
    delay = float(env_get(MOCK_DELAY_ENV, "0") or 0.0)
    if delay > 0.0:
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    mode = "svs" if op == "render_score" else "svc"
    model_path = str(payload.get("model_path") or "")
    config_path = str(payload.get("config_path") or "")
    device = str(payload.get("device") or "cpu")
    precision = str(payload.get("precision") or env_get(SOULX_PRECISION_ENV, "auto") or "auto").strip().lower() or "auto"
    if precision == "auto":
        precision = "fp32"
    warm_hit = (
        cache.get("mode") == mode
        and cache.get("model_path") == model_path
        and cache.get("config_path") == config_path
        and cache.get("device") == device
        and cache.get("precision") == precision
    )
    load_t0 = time.perf_counter()
    if not warm_hit:
        cache.update(
            {
                "mode": mode,
                "model_path": model_path,
                "config_path": config_path,
                "device": device,
                "precision": precision,
                "model": f"mock-{mode}",
            }
        )
    load_ms = 0.0 if warm_hit else round((time.perf_counter() - load_t0) * 1000.0 + 0.5, 2)

    infer_t0 = time.perf_counter()
    duration_s, midi_pitch = _mock_duration_and_pitch(payload, op)
    sr = 24000
    frames = max(240, int(round(duration_s * sr)))
    t = np.arange(frames, dtype=np.float32) / float(sr)
    freq = 440.0 * (2.0 ** ((max(24, min(96, midi_pitch)) - 69) / 12.0))
    precision_fallback = ""
    if (
        precision in {"fp16", "bf16"}
        and env_get(MOCK_FORCE_SILENCE_ENV, "") == "1"
        and not cache.get("_mock_fallback_used")
    ):
        cache["_mock_fallback_used"] = True
        precision = "fp32"
        precision_fallback = "fp32"
        cache["precision"] = "fp32"
    audio = (0.18 * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)
    save_dir = Path(str(payload["save_dir"]))
    save_dir.mkdir(parents=True, exist_ok=True)
    generated = save_dir / "generated.wav"
    sf.write(str(generated), audio, sr)
    infer_ms = round((time.perf_counter() - infer_t0) * 1000.0, 2)
    return {
        "ok": True,
        "output_path": str(generated),
        "warm_hit": warm_hit,
        "mode": mode,
        "precision": precision,
        "precision_fallback": precision_fallback,
        "stage_timings_ms": {"load_ms": load_ms, "infer_ms": infer_ms},
        "pid": os.getpid(),
    }


def _ensure_real_model(
    payload: dict[str, Any],
    op: str,
    cache: dict[str, Any],
    *,
    force_fp32: bool = False,
):
    repo = Path(strip_windows_verbatim_prefix(str(payload["repo"]))).resolve()
    repo = Path(strip_windows_verbatim_prefix(str(repo)))
    mode = "svs" if op == "render_score" else "svc"
    model_path = str(payload["model_path"])
    config_path = str(payload.get("config_path") or "soulxsinger/config/soulxsinger.yaml")
    device = str(payload.get("device") or "cuda")
    if force_fp32:
        requested_precision = "fp32"
        precision, use_fp16 = ("fp32", False)
    else:
        precision, use_fp16 = resolve_soulx_precision(device, payload.get("precision"))
        requested_precision = precision
        fallback_keys = cache.setdefault("fallback_fp32_keys", set())
        if precision != "fp32" and (mode, model_path, config_path, device, precision) in fallback_keys:
            precision, use_fp16 = ("fp32", False)

    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    sanitize_windows_verbatim_runtime_paths()
    if Path.cwd().resolve() != repo and repo.is_dir():
        os.chdir(repo)

    warm_hit = (
        not force_fp32
        and cache.get("mode") == mode
        and cache.get("model_path") == model_path
        and cache.get("config_path") == config_path
        and cache.get("device") == device
        and cache.get("precision") == precision
        and cache.get("model") is not None
    )
    module_name = "cli.inference" if mode == "svs" else "cli.inference_svc"
    ensure_huggingface_hub_compat()
    try:
        mod = __import__(module_name, fromlist=["build_model", "process", "load_config"])
        load_config = mod.load_config
        build_model = mod.build_model
        _ = mod.process
    except (ImportError, AttributeError) as exc:
        raise _ProtocolFallbackError(f"incompatible upstream entrypoint {module_name}: {exc}") from exc

    load_t0 = time.perf_counter()
    if not warm_hit:
        if str(device).strip().lower().startswith("cuda"):
            try:
                import torch  # type: ignore

                if not torch.cuda.is_available():
                    raise EngineUnavailable(
                        "SoulX-Singer requires a CUDA or supported AMD ROCm GPU; no compatible PyTorch GPU device is available."
                    )
            except ImportError as exc:
                raise EngineUnavailable("SoulX-Singer requires PyTorch with CUDA or AMD ROCm support.") from exc
        cache["model"] = None
        cache["config"] = None
        _release_torch_cache()
        _configure_torch_runtime(device)
        config = load_config(config_path)
        model = build_model(
            model_path=model_path,
            config=config,
            device=device,
            use_fp16=use_fp16,
        )
        _enable_soulx_sdpa_attention(model)
        if precision in {"bf16", "fp16"}:
            _configure_soulx_mixed_precision(model, precision)
        model = _maybe_compile_soulx_model(model)
        cache.update(
            {
                "mode": mode,
                "model_path": model_path,
                "config_path": config_path,
                "device": device,
                "precision": precision,
                "requested_precision": requested_precision,
                "use_fp16": use_fp16,
                "config": config,
                "model": model,
            }
        )
        load_ms = round((time.perf_counter() - load_t0) * 1000.0, 2)
    else:
        load_ms = 0.0
        _configure_torch_runtime(device)
    return mod, cache["config"], cache["model"], warm_hit, precision, bool(cache.get("use_fp16", False)), load_ms


def _run_real_op(payload: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    op = str(payload.get("op") or "")
    mod, config, model, warm_hit, precision, use_fp16, load_ms = _ensure_real_model(payload, op, cache)
    save_dir = Path(str(payload["save_dir"]))
    save_dir.mkdir(parents=True, exist_ok=True)

    def _build_args(flag_fp16: bool) -> SimpleNamespace:
        if op == "render_score":
            return SimpleNamespace(
                device=str(payload.get("device") or "cuda"),
                model_path=str(payload["model_path"]),
                config=str(payload.get("config_path") or "soulxsinger/config/soulxsinger.yaml"),
                prompt_wav_path=str(payload["prompt_wav_path"]),
                prompt_metadata_path=str(payload["prompt_metadata_path"]),
                target_metadata_path=str(payload["target_metadata_path"]),
                phoneset_path=str(payload.get("phoneset_path") or "soulxsinger/utils/phoneme/phone_set.json"),
                save_dir=str(save_dir),
                pitch_shift=int(payload.get("pitch_shift") or 0),
                auto_shift=bool(payload.get("auto_shift", False)),
                control=str(payload.get("control") or "score"),
                use_fp16=flag_fp16,
            )
        return SimpleNamespace(
            device=str(payload.get("device") or "cuda"),
            model_path=str(payload["model_path"]),
            config=str(payload.get("config_path") or "soulxsinger/config/soulxsinger.yaml"),
            prompt_wav_path=str(payload["prompt_wav_path"]),
            target_wav_path=str(payload["target_wav_path"]),
            prompt_f0_path=str(payload["prompt_f0_path"]),
            target_f0_path=str(payload["target_f0_path"]),
            save_dir=str(save_dir),
            pitch_shift=int(payload.get("pitch_shift") or 0),
            auto_shift=bool(payload.get("auto_shift", False)),
            use_fp16=flag_fp16,
        )

    def _invoke(target_mod, target_cfg, target_model, target_precision: str, target_fp16: bool) -> None:
        _ = target_precision
        try:
            import torch  # type: ignore

            infer_ctx = torch.inference_mode() if hasattr(torch, "inference_mode") else nullcontext()
        except Exception:
            infer_ctx = nullcontext()

        args = _build_args(target_fp16)
        with infer_ctx:
            target_mod.process(args, target_cfg, target_model)

    def _should_fallback_to_fp32(exc: BaseException) -> bool:
        if isinstance(
            exc,
            (FileNotFoundError, PermissionError, IsADirectoryError, OSError, ValueError, KeyError, TypeError, MemoryError),
        ):
            return False
        if type(exc).__name__ == "OutOfMemoryError":
            return False
        msg = str(exc).lower()
        if "out of memory" in msg or "cudaerrormemoryallocation" in msg:
            return False
        return bool(_SOULX_FP32_FALLBACK_RE.search(msg) or "expected scalar type" in msg)

    infer_t0 = time.perf_counter()
    precision_fallback = ""
    generated = save_dir / "generated.wav"
    try:
        _invoke(mod, config, model, precision, use_fp16)
        if not generated.exists() or not _generated_wav_is_usable(generated):
            raise RuntimeError(f"{precision} produced missing, non-finite, or silent vocal output")
    except Exception as exc:
        if precision == "fp32" or not _should_fallback_to_fp32(exc):
            raise
        mode_key = "svs" if op == "render_score" else "svc"
        cache.setdefault("fallback_fp32_keys", set()).add(
            (
                mode_key,
                str(payload["model_path"]),
                str(payload.get("config_path") or "soulxsinger/config/soulxsinger.yaml"),
                str(payload.get("device") or "cuda"),
                precision,
            )
        )
        mod, config, model, _warm, precision, use_fp16, reload_ms = _ensure_real_model(payload, op, cache, force_fp32=True)
        load_ms = round(load_ms + reload_ms, 2)
        precision_fallback = "fp32"
        _invoke(mod, config, model, "fp32", False)
        if not generated.exists() or not _generated_wav_is_usable(generated):
            raise RuntimeError("fp32 fallback produced missing, non-finite, or silent vocal output") from None

    infer_ms = round((time.perf_counter() - infer_t0) * 1000.0, 2)
    generated = save_dir / "generated.wav"
    if not generated.exists():
        raise RuntimeError(f"SoulX worker finished without writing {generated}")
    return {
        "ok": True,
        "output_path": str(generated),
        "warm_hit": warm_hit,
        "mode": cache.get("mode"),
        "precision": precision,
        "precision_fallback": precision_fallback,
        "stage_timings_ms": {"load_ms": load_ms, "infer_ms": infer_ms},
        "pid": os.getpid(),
    }


def _worker_main() -> int:
    sanitize_windows_verbatim_runtime_paths()
    ensure_huggingface_hub_compat()
    protocol_out = sys.stdout
    sys.stdout = sys.stderr
    backend = (env_get(WORKER_BACKEND_ENV, "real") or "real").strip().lower() or "real"
    cache: dict[str, Any] = {
        "mode": None,
        "model_path": None,
        "config_path": None,
        "device": None,
        "config": None,
        "model": None,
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
                    {"ok": True, "op": "ping", "pid": os.getpid(), "loaded_mode": cache.get("mode")},
                )
                continue
            if op == "shutdown":
                cache["model"] = None
                cache["config"] = None
                cache["mode"] = None
                _release_torch_cache()
                _emit_protocol(protocol_out, {"ok": True, "op": "shutdown", "pid": os.getpid()})
                break
            if op not in {"render_score", "convert_voice"}:
                raise ValueError(f"unsupported worker op: {op!r}")
            if backend == "mock":
                reply = _run_mock_op(payload, cache)
            else:
                reply = _run_real_op(payload, cache)
            _emit_protocol(protocol_out, reply)
        except _ProtocolFallbackError as exc:
            cache["model"] = None
            cache["config"] = None
            cache["mode"] = None
            _release_torch_cache()
            _emit_protocol(protocol_out, {"ok": False, "error": str(exc), "protocol_fallback": True})
        except Exception as exc:
            cache["model"] = None
            cache["config"] = None
            cache["mode"] = None
            _release_torch_cache()
            _emit_protocol(protocol_out, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return 0


class SoulXWorkerManager:
    """Host-side lifecycle manager for one persistent resident SoulX worker subprocess."""

    def __init__(
        self,
        repo: Path,
        device: str = "cuda",
        *,
        idle_timeout_s: float | None = None,
        on_start: Callable[[], None] | None = None,
    ):
        self.repo = Path(repo).resolve()
        self.device = device
        self._on_start = on_start
        if idle_timeout_s is None:
            raw_idle = env_get("BDF_STUDIO_SOULX_IDLE_TIMEOUT_S")
            if raw_idle is not None and raw_idle.strip():
                try:
                    parsed = float(raw_idle.strip())
                    self.idle_timeout_s = parsed if math.isfinite(parsed) else DEFAULT_SOULX_IDLE_TIMEOUT_S
                except ValueError:
                    self.idle_timeout_s = DEFAULT_SOULX_IDLE_TIMEOUT_S
            else:
                self.idle_timeout_s = DEFAULT_SOULX_IDLE_TIMEOUT_S
        else:
            parsed = float(idle_timeout_s)
            if not math.isfinite(parsed):
                raise ValueError("idle_timeout_s must be finite")
            self.idle_timeout_s = parsed
        self._state_lock = threading.RLock()
        self._request_lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._current_mode: str | None = None
        self._model_path: str | None = None
        self._renders_completed: int = 0
        self._warm_hits: int = 0
        self._last_used_at: float | None = None
        self._last_precision: str = "fp32"
        self._last_precision_fallback: str = ""
        self._last_stage_timings_ms: dict[str, float] = {}
        self._idle_timer: threading.Timer | None = None
        self._idle_generation: int = 0
        self._in_flight: int = 0
        self._stderr_tail: deque[str] = deque(maxlen=200)
        self._stderr_thread: threading.Thread | None = None

        self_ref = weakref.ref(self)
        atexit.register(lambda ref=self_ref: (mgr := ref()) is not None and mgr.unload())

    @property
    def current_mode(self) -> str | None:
        with self._state_lock:
            if self._proc is None or self._proc.poll() is not None:
                return None
            return self._current_mode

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
        from bdf_studio.core.engine_env import engine_python_executable, engine_subprocess_env

        clean_repo = strip_windows_verbatim_prefix(str(self.repo.resolve()))
        env = engine_subprocess_env(extra_paths=(clean_repo,), include_cache_dirs=True)
        apply_rocm_subprocess_env(env)

        cmd = [engine_python_executable(), "-m", "bdf_studio.engines.soulx_worker"]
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
        self._current_mode = None
        self._model_path = None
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
        timeout_s: float = DEFAULT_SOULX_REQUEST_TIMEOUT_S,
    ) -> dict[str, Any]:
        timeout_val = float(timeout_s)
        if not math.isfinite(timeout_val) or timeout_val <= 0.0:
            raise ValueError("timeout_s must be a finite positive number")
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("SoulX worker render cancelled")

        op = str(payload.get("op") or "")
        requested_mode = "svs" if op == "render_score" else "svc" if op == "convert_voice" else None
        line_text = json.dumps(payload, ensure_ascii=False) + "\n"

        with self._request_lock:
            with self._state_lock:
                self._in_flight += 1
            try:
                proc = self._ensure_process()
                if proc.stdin is None or proc.stdout is None:
                    self._unload_locked()
                    raise SoulXWorkerProtocolError("SoulX worker pipes are unavailable")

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
                    raise SoulXWorkerProtocolError(f"failed writing request to SoulX worker: {exc}") from exc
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
                            raise JobCancelled("SoulX worker render cancelled")
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            self._kill_for_cancellation(proc)
                            raise SoulXWorkerProtocolError(f"SoulX worker timed out after {timeout_val:.0f}s")
                        try:
                            reply_line, read_exc = result_queue.get(timeout=min(0.05, remaining))
                            if read_exc is not None:
                                self._unload_locked()
                                raise SoulXWorkerProtocolError(f"SoulX worker read failed: {read_exc}") from read_exc
                            raw_reply = reply_line
                            break
                        except queue.Empty:
                            if proc.poll() is not None and result_queue.empty():
                                # Wait briefly for EOF from reader
                                try:
                                    reply_line, _ = result_queue.get(timeout=0.1)
                                    raw_reply = reply_line
                                    break
                                except queue.Empty:
                                    raw_reply = ""
                                    break
                except (JobCancelled, SoulXWorkerProtocolError):
                    raise
                except BaseException:
                    self._kill_for_cancellation(proc)
                    raise

                if not raw_reply or not raw_reply.strip():
                    stderr_tail = self._drain_stderr_tail(proc)
                    self._unload_locked()
                    raise SoulXWorkerProtocolError(f"SoulX worker exited unexpectedly: {stderr_tail}")

                try:
                    response = json.loads(raw_reply)
                except ValueError as exc:
                    stderr_tail = self._drain_stderr_tail(proc)
                    self._unload_locked()
                    raise SoulXWorkerProtocolError(f"SoulX worker returned malformed JSON: {exc}; {stderr_tail}") from exc

                if not isinstance(response, dict):
                    self._unload_locked()
                    raise SoulXWorkerProtocolError("SoulX worker returned non-object response")

                if not response.get("ok"):
                    if response.get("protocol_fallback"):
                        self._unload_locked()
                        raise SoulXWorkerProtocolError(
                            str(response.get("error") or "SoulX worker protocol fallback requested")
                        )
                    with self._state_lock:
                        self._current_mode = None
                        self._model_path = None
                        self._schedule_idle_timer_locked(delay_s=max(self.idle_timeout_s, POST_REQUEST_GRACE_S))
                    raise EngineUnavailable(str(response.get("error") or "SoulX worker inference failed"))

                with self._state_lock:
                    self._renders_completed += 1
                    if response.get("warm_hit"):
                        self._warm_hits += 1
                    self._last_used_at = time.time()
                    self._current_mode = str(response.get("mode") or requested_mode) if (response.get("mode") or requested_mode) else None
                    if payload.get("model_path"):
                        self._model_path = str(payload["model_path"])
                    if response.get("precision"):
                        self._last_precision = str(response["precision"])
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
            logger.error("SoulX worker stderr:\n%s", raw)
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
                self._current_mode = None
                self._model_path = None
        try:
            terminate_process_tree(proc)
        finally:
            self._close_process_pipes(proc)

    def _unload_locked(self) -> bool:
        with self._state_lock:
            self._cancel_idle_timer_locked()
            proc = self._proc
            self._proc = None
            self._current_mode = None
            self._model_path = None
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
                "mode": self._current_mode if alive else None,
                "model_path": self._model_path if alive else None,
                "renders_completed": self._renders_completed,
                "warm_hits": self._warm_hits,
                "idle_timeout_s": self.idle_timeout_s,
                "last_used_at": self._last_used_at,
                "device": self.device,
                "last_precision": self._last_precision,
                "last_precision_fallback": self._last_precision_fallback,
                "last_stage_timings_ms": dict(self._last_stage_timings_ms),
            }


if __name__ == "__main__":
    raise SystemExit(_worker_main())
