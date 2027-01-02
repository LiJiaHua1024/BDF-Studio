"""OpenUtau-compatible ONNX DiffSinger engine for BDF Studio.

Implements warm ORT session caching (with VRAMManager eviction), per-module speaker
embedding mixing, duration prediction (linguistic + dur.onnx), AI pitch curve
prediction (linguistic + pitch.onnx), true neural variance conditioning (linguistic
+ variance.onnx for Air/Breathiness, Tension, Energy, Falsetto/Voicing), diffusion
acoustic synthesis (acoustic.onnx), and neural vocoding (nsf_hifigan / vocoder.onnx).
"""
from __future__ import annotations

import gc
import hashlib
import importlib.metadata
import inspect
import json
import logging
import math
import os
import sys
import threading
import time
import uuid
import weakref
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from scipy import signal as scipy_signal

from bdf_studio.core.diffsinger_library import (
    DiffSingerLibrary,
    DiffSingerVocoderInfo,
    DiffSingerVoicebank,
)
from bdf_studio.core.gpu_detection import (
    has_hardware_directml_adapter,
    preferred_directml_device_id,
)
from bdf_studio.core.models import Project, Track
from bdf_studio.core.pitch import (
    CompiledPitchEnvelope,
    midi_to_hz,
    note_expression_cents,
)
from bdf_studio.core.platform_utils import atomic_replace, env_get, is_windows, runtime_cache_dir

from .base import EngineUnavailable
from .diffsinger_phonemes import (
    DsPhonemeResources,
    ResolvedNotePhonemes,
    build_diffsinger_note_sequence,
    load_voicebank_phoneme_resources,
)
from .processes import CancellationToken, JobCancelled
from .vram import VRAMManager, query_cuda_visible_nvidia_gpu, vram_manager

logger = logging.getLogger(__name__)

HEAD_FRAMES = 8
TAIL_FRAMES = 8
_LN10 = 2.302585092994046
_LOG10E = 0.4342944819032518
DIFFSINGER_QUALITY_PRESETS: dict[str, int] = {
    "draft": 8,
    "balanced": 12,
    "hq": 20,
}
DIFFSINGER_PHRASE_REST_SPLIT_MS = 250.0
DIFFSINGER_PRECISION_ENV = "BDF_STUDIO_DIFFSINGER_PRECISION"
_MAX_PREDICTOR_CACHE = 32
_MAX_PHRASE_CACHE = 32
_WINDOWS_ORT_DLL_DIR_HANDLES: list[object] = []
_ORT_CUDA_PRELOAD_LOCK = threading.Lock()
_ORT_CUDA_PRELOADED = False


def preload_ort_cuda_libraries(*, force: bool = False) -> list[str]:
    """Register wheel-installed CUDA/cuDNN DLL directories for ONNX Runtime on Windows.

    Mirrors ``preload_ctranslate2_cuda_libraries`` without importing ``torch``, so
    ``CUDAExecutionProvider`` finds cuDNN 9 / CUDA 12 libraries shipped inside
    ``torch/lib`` or ``nvidia/*/bin`` without initializing a PyTorch CUDA context.
    """
    global _ORT_CUDA_PRELOADED
    if not is_windows():
        return []
    with _ORT_CUDA_PRELOAD_LOCK:
        if _ORT_CUDA_PRELOADED and not force:
            return []
        added: list[str] = []
        site_roots: list[Path] = []
        ort_file = getattr(ort, "__file__", None)
        if ort_file:
            try:
                site_roots.append(Path(ort_file).resolve().parents[1])
            except Exception:
                pass
        prefix_site = Path(sys.prefix) / "Lib" / "site-packages"
        if prefix_site not in site_roots:
            site_roots.append(prefix_site)

        rel_dirs = (
            Path("nvidia") / "cudnn" / "bin",
            Path("nvidia") / "cublas" / "bin",
            Path("nvidia") / "cuda_runtime" / "bin",
            Path("nvidia") / "cufft" / "bin",
            Path("nvidia") / "curand" / "bin",
            Path("nvidia") / "cusolver" / "bin",
            Path("nvidia") / "cusparse" / "bin",
            Path("nvidia") / "nvjitlink" / "bin",
            Path("torch") / "lib",
        )
        path_entries = [item for item in os.environ.get("PATH", "").split(os.pathsep) if item]
        add_dll_directory = getattr(os, "add_dll_directory", None)
        seen: set[str] = set()
        for root in site_roots:
            for rel in rel_dirs:
                candidate = root / rel
                text = str(candidate)
                if text in seen or not candidate.is_dir():
                    continue
                seen.add(text)
                if callable(add_dll_directory):
                    try:
                        _WINDOWS_ORT_DLL_DIR_HANDLES.append(add_dll_directory(text))
                    except OSError:
                        pass
                if text not in path_entries:
                    path_entries.insert(0, text)
                added.append(text)
        if added:
            os.environ["PATH"] = os.pathsep.join(path_entries)
        preload_fn = getattr(ort, "preload_dlls", None)
        if callable(preload_fn):
            try:
                preload_fn(cuda=True, cudnn=True)
            except TypeError:
                try:
                    preload_fn()
                except Exception:
                    pass
            except Exception:
                pass
        _ORT_CUDA_PRELOADED = True
        return added


def _has_ort_dist(name: str) -> bool:
    try:
        importlib.metadata.version(name)
        return True
    except importlib.metadata.PackageNotFoundError:
        return False
    except Exception:
        return False


def _detect_ort_package_conflict() -> tuple[bool, bool]:
    """Return ``(has_cpu_dist, has_gpu_dist)`` from package metadata."""
    return _has_ort_dist("onnxruntime"), _has_ort_dist("onnxruntime-gpu")


def _detect_ort_dists() -> tuple[bool, bool, bool]:
    """Return ``(has_cpu_dist, has_gpu_dist, has_dml_dist)`` from package metadata."""
    has_cpu, has_gpu = _detect_ort_package_conflict()
    return has_cpu, has_gpu, _has_ort_dist("onnxruntime-directml")


def resolve_diffsinger_quality_steps(
    quality: str | None = None,
    steps: int | None = None,
) -> int:
    """Resolve optional Draft/Balanced/HQ preset names or explicit integer step counts."""
    if steps is not None:
        if isinstance(steps, bool) or (
            isinstance(steps, float) and (not math.isfinite(steps) or not steps.is_integer())
        ):
            raise ValueError("diffsinger_steps must be an integer between 1 and 200")
        value = int(steps)
        if not 1 <= value <= 200:
            raise ValueError("diffsinger_steps must be between 1 and 200")
        return value
    raw_q = str(quality or "").strip().lower()
    if not raw_q:
        return DIFFSINGER_QUALITY_PRESETS["hq"]
    if raw_q in DIFFSINGER_QUALITY_PRESETS:
        return DIFFSINGER_QUALITY_PRESETS[raw_q]
    raise ValueError("diffsinger_quality must be draft, balanced, or hq")
# Minimal valid ONNX IRv8 (opset 13) Identity(x)->y graph used to verify whether
# CUDA/DirectML execution providers initialize cleanly before model load.
_IDENTITY_PROBE_ONNX = (
    b"\x08\x08B\x02\x10\r:;\n\x10\n\x01x\x12\x01y\"\x08Identity\x12\x05probe"
    b"Z\x0f\n\x01x\x12\n\n\x08\x08\x01\x12\x04\n\x02\x08\x01"
    b"b\x0f\n\x01y\x12\n\n\x08\x08\x01\x12\x04\n\x02\x08\x01"
)


@dataclass
class _PaddedSegment:
    phoneme: str
    duration_ms: float
    duration_frames: int
    start_ms: float
    end_ms: float
    note_index: int
    midi: int
    lang_id: int
    is_vowel: bool
    is_glide: bool
    is_rest: bool
    note_id: str = ""
    manual_locked: bool = False


@dataclass
class _SessionCacheEntry:
    path: str
    mtime_ns: int
    providers: tuple[str, ...]
    session: ort.InferenceSession
    precision: str = "fp32"
    requested_providers: tuple[str, ...] = ()


def _round_half_even_frame(accumulated_ms: float, frame_ms: float) -> int:
    return int(round(accumulated_ms / frame_ms))


def _durations_ms_to_frames(durations_ms: list[float], frame_ms: float) -> list[int]:
    result: list[int] = []
    acc = 0.0
    prev = 0
    for d in durations_ms:
        dur = max(0.0, float(d))
        acc += dur
        frame = _round_half_even_frame(acc, frame_ms)
        frames = max(0, frame - prev)
        result.append(frames)
        prev = prev + frames
    return result


def _fit_duration_sum(durations: list[int], total_frames: int) -> list[int]:
    if not durations:
        return durations
    res = list(durations)
    delta = int(total_frames) - sum(res)
    res[-1] += delta
    if res[-1] < 0:
        deficit = -res[-1]
        res[-1] = 0
        for i in range(len(res) - 2, -1, -1):
            if deficit <= 0:
                break
            take = min(res[i], deficit)
            res[i] -= take
            deficit -= take
    return [max(0, int(x)) for x in res]


def _pack_scalar_or_1d(session: ort.InferenceSession, input_name: str, value: float | int, dtype: Any) -> np.ndarray:
    meta = next((inp for inp in session.get_inputs() if inp.name == input_name), None)
    if meta is not None and len(meta.shape) == 0:
        return np.array(value, dtype=dtype)
    return np.array([value], dtype=dtype)


def _session_input_names(session: ort.InferenceSession) -> set[str]:
    return {inp.name for inp in session.get_inputs()}


def _session_input_shapes(session: ort.InferenceSession) -> dict[str, list[Any]]:
    return {inp.name: list(inp.shape) for inp in session.get_inputs()}


def _sample_automation_frames(
    points: list[Any],
    project: Project,
    frame_times_s: np.ndarray,
    default_value: float = 0.5,
) -> np.ndarray:
    if not points or len(frame_times_s) == 0:
        return np.full(len(frame_times_s), default_value, dtype=np.float32)
    ordered = sorted(points, key=lambda p: p.ticks)
    p_times = np.array([project.ticks_to_seconds(p.ticks) for p in ordered], dtype=np.float64)
    p_vals = np.clip(np.array([float(p.value) for p in ordered], dtype=np.float64), 0.0, 1.0)
    vals = np.interp(frame_times_s, p_times, p_vals, left=p_vals[0], right=p_vals[-1])
    return vals.astype(np.float32)


def _discrete_speedup_and_depth(steps: int, depth: float, *, use_variable_depth: bool, max_timesteps: int = 1000) -> tuple[int, int | None]:
    safe_steps = max(1, int(steps))
    if use_variable_depth:
        int_depth = max(1, min(max_timesteps, int(round(float(depth) * max_timesteps))))
        speedup = max(1, int_depth // safe_steps)
        while int_depth % speedup != 0 and speedup > 1:
            speedup -= 1
        int_depth = (int_depth // speedup) * speedup
        return int(speedup), int(int_depth)
    speedup = max(1, max_timesteps // safe_steps)
    while max_timesteps % speedup != 0 and speedup > 1:
        speedup -= 1
    return int(speedup), None


def validate_speaker_mix(
    voicebank: DiffSingerVoicebank,
    speaker_mix: dict[str, float] | None,
) -> dict[str, float]:
    """Validate and normalize weighted spk_embed VoiceMix weights for multi-speaker voicebanks."""
    if not speaker_mix:
        return {}
    speakers = list(voicebank.speakers or [])
    if len(speakers) < 2:
        raise ValueError(
            "VoiceMix requires a multi-speaker DiffSinger voicebank (>=2 speakers); "
            "single-speaker voicebanks and SoulX cannot mix speaker embeddings"
        )
    known = set(speakers)
    cleaned: dict[str, float] = {}
    for raw_name, raw_weight in speaker_mix.items():
        name = str(raw_name or "").strip()
        if not name or name not in known:
            raise ValueError(f"Unknown DiffSinger speaker {raw_name!r} for voicebank {voicebank.name} ({speakers})")
        if isinstance(raw_weight, bool):
            raise ValueError(f"Speaker weight for {name!r} must be numeric")
        w = float(raw_weight)
        if not math.isfinite(w) or w < 0.0:
            raise ValueError(f"Speaker weight for {name!r} must be finite and non-negative")
        cleaned[name] = w
    total = sum(cleaned.values())
    if total <= 1e-9:
        raise ValueError("diffsinger_speaker_mix must assign a positive weight to at least one speaker")
    return {name: round(w / total, 6) for name, w in cleaned.items()}


@dataclass
class DiffSingerSynthesisResult:
    audio: np.ndarray
    sample_rate: int
    predicted_times: np.ndarray
    predicted_f0_hz: np.ndarray
    predicted_midi: np.ndarray
    phoneme_timings: list[dict[str, Any]] = field(default_factory=list)
    expression_mode: str = "neural_variance"
    neural_channels: list[str] = field(default_factory=list)
    voicebank_id: str = ""
    vocoder_id: str = ""
    stage_timings_ms: dict[str, float] = field(default_factory=dict)


def _build_word_div_and_dur(segments: list[_PaddedSegment], ph_dur: list[int]) -> tuple[np.ndarray, np.ndarray]:
    # Unified word boundary definition shared by dur, pitch, and variance predictors
    # so the shared linguistic encoder always receives identical word_div/word_dur (ENG-A-01).
    word_starts = [
        i
        for i in range(1, len(segments) - 1)
        if segments[i].is_vowel or segments[i].is_rest or segments[i].phoneme in {"SP", "AP"}
    ]
    if len(segments) <= 2:
        word_div_list = [1] * len(segments)
    else:
        if not word_starts:
            word_starts = [max(1, len(segments) - 2)]
        tail_idx = len(segments) - 1
        word_div_list = [word_starts[0]]
        word_div_list.extend(b - a for a, b in zip(word_starts, word_starts[1:], strict=False))
        word_div_list.append(tail_idx - word_starts[-1])
        word_div_list.append(1)
    word_dur_list: list[int] = []
    off = 0
    for count in word_div_list:
        word_dur_list.append(max(1, sum(ph_dur[off:off + count])))
        off += count
    return np.array([word_div_list], dtype=np.int64), np.array([word_dur_list], dtype=np.int64)


class DiffSingerEngine:
    """Thread-safe warm-cached OpenUtau DiffSinger ONNX inference engine."""

    def __init__(
        self,
        library: DiffSingerLibrary | None = None,
        *,
        data_dir: Path | None = None,
        vram: VRAMManager | None = None,
        force_cpu: bool = False,
        enable_worker_proxy: bool = True,
    ) -> None:
        self.library = library if library is not None else DiffSingerLibrary(data_dir=data_dir)
        self.vram = vram if vram is not None else vram_manager
        self.force_cpu = bool(force_cpu)
        self.enable_worker_proxy = bool(enable_worker_proxy)
        self._worker = None
        self._lock = threading.RLock()
        self._sessions: dict[str, _SessionCacheEntry] = {}
        self._predictor_cache: OrderedDict[str, tuple[list[int], np.ndarray]] = OrderedDict()
        self._phrase_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._renders_completed = 0
        self._session_hits = 0
        self._predictor_cache_hits = 0
        self._phrase_cache_hits = 0
        self._intra_op_threads = 0
        self._last_precision = "fp32"
        self._last_precision_fallback = ""
        self._last_fallback_reason = ""
        self._failed_gpu_provider = ""
        self._cpu_fallback_models: set[str] = set()
        self._fp32_fallback_models: set[str] = set()
        self._active_providers: tuple[str, ...] = ()
        self._probed_providers: tuple[str, ...] | None = None
        self._vram_owner_id = f"diffsinger:{uuid.uuid4().hex}"
        self._vram_local = threading.local()
        if hasattr(self.vram, "register_eviction_hook"):
            engine_ref = weakref.ref(self)

            def _evict_sessions() -> None:
                eng = engine_ref()
                if eng is not None:
                    eng.unload()

            if self._vram_method_accepts(self.vram.register_eviction_hook, "owner_id"):
                self.vram.register_eviction_hook(
                    "diffsinger", _evict_sessions, owner_id=self._vram_owner_id, owner=self
                )
            else:
                self.vram.register_eviction_hook("diffsinger", _evict_sessions)

    @staticmethod
    def _vram_method_accepts(method: Any, param_name: str) -> bool:
        try:
            sig = inspect.signature(method)
        except (TypeError, ValueError):
            return False
        return param_name in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )

    def _has_gpu_sessions(self) -> bool:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return True
            return any(
                entry.providers and entry.providers[0] in {"CUDAExecutionProvider", "DmlExecutionProvider", "ROCMExecutionProvider"}
                for entry in self._sessions.values()
            )

    @contextmanager
    def _acquire_vram(
        self,
        cancellation: CancellationToken | None = None,
        *,
        timeout_s: float | None = None,
        force_gpu: bool = False,
    ):
        depth = int(getattr(self._vram_local, "depth", 0))
        if depth > 0:
            self._vram_local.depth = depth + 1
            try:
                yield
            finally:
                self._vram_local.depth = depth
            return
        uses_gpu = force_gpu
        if not uses_gpu:
            providers = self._providers()
            uses_gpu = bool(
                providers
                and providers[0] in {"CUDAExecutionProvider", "DmlExecutionProvider", "ROCMExecutionProvider"}
            )
        if not uses_gpu or not hasattr(self.vram, "acquire"):
            self._vram_local.depth = 1
            try:
                yield
            finally:
                self._vram_local.depth = 0
            return
        kwargs: dict[str, Any] = {}
        if self._vram_method_accepts(self.vram.acquire, "already_resident_gb"):
            kwargs["already_resident_gb"] = 1.5 if self._has_gpu_sessions() else 0.0
        if self._vram_method_accepts(self.vram.acquire, "cancel_check"):
            kwargs["cancel_check"] = (lambda: bool(cancellation.cancelled)) if cancellation is not None else None
        if self._vram_method_accepts(self.vram.acquire, "owner_id"):
            kwargs["owner_id"] = self._vram_owner_id
        if timeout_s is not None and self._vram_method_accepts(self.vram.acquire, "timeout_s"):
            kwargs["timeout_s"] = timeout_s
        cm = self.vram.acquire("diffsinger", 1.5, **kwargs) if kwargs else nullcontext()
        with cm:
            self._vram_local.depth = 1
            try:
                yield
            finally:
                self._vram_local.depth = 0

    def _uses_worker_proxy(self) -> bool:
        if not self.enable_worker_proxy:
            return False
        from bdf_studio.engines.diffsinger_worker import should_use_diffsinger_worker

        return should_use_diffsinger_worker(force_cpu=self.force_cpu)

    def _get_worker(self):
        with self._lock:
            if self._worker is None:
                from bdf_studio.engines.diffsinger_worker import DiffSingerWorkerManager

                self._worker = DiffSingerWorkerManager(
                    voicebanks_dir=self.library.voicebanks_dir,
                    vocoders_dir=self.library.vocoders_dir,
                )
            return self._worker

    def invalidate_worker_routing(self) -> None:
        with self._lock:
            worker = self._worker
            self._worker = None
        if worker is not None:
            worker.unload()

    def shutdown(self) -> None:
        """Unload cached ONNX sessions and unregister this engine's VRAM eviction hook."""
        self.invalidate_worker_routing()
        self.unload()
        if hasattr(self.vram, "unregister_eviction_hook"):
            if self._vram_method_accepts(self.vram.unregister_eviction_hook, "owner_id"):
                self.vram.unregister_eviction_hook("diffsinger", owner_id=self._vram_owner_id)
            else:
                self.vram.unregister_eviction_hook("diffsinger")

    def _probe_provider_runtime(self, providers: tuple[str, ...]) -> None:
        self._probed_providers = providers
        if not providers or providers[0] == "CPUExecutionProvider":
            return
        if providers[0] == "CUDAExecutionProvider":
            preload_ort_cuda_libraries()
        try:
            opts = self._make_session_options(providers[0])
            session = ort.InferenceSession(_IDENTITY_PROBE_ONNX, sess_options=opts, providers=list(providers))
        except (TypeError, AttributeError):
            # Path-only fake InferenceSession stubs in tests do not accept raw bytes.
            return
        except Exception as exc:
            logger.warning("DiffSinger %s runtime probe failed (%s); falling back to CPUExecutionProvider", providers[0], exc)
            self._failed_gpu_provider = providers[0]
            self._active_providers = ("CPUExecutionProvider",)
            self._last_fallback_reason = f"{providers[0]} failed runtime probe: {exc}"
            return
        actual = tuple(session.get_providers()) if hasattr(session, "get_providers") else tuple(providers)
        if providers[0] not in actual:
            self._active_providers = actual or ("CPUExecutionProvider",)
            reason = (
                f"{providers[0]} unavailable at runtime (active: {', '.join(self._active_providers)}); "
                "check CUDA/cuDNN runtime libraries or DirectML"
            )
            logger.warning("DiffSinger %s; falling back cleanly to %s", reason, self._active_providers)
            self._failed_gpu_provider = providers[0]
            self._last_fallback_reason = reason

    def _providers(self) -> tuple[str, ...]:
        if self.force_cpu or env_get("BDF_STUDIO_DIFFSINGER_CPU") == "1":
            return ("CPUExecutionProvider",)
        pref = str(env_get("BDF_STUDIO_DIFFSINGER_PROVIDER", "auto") or "auto").strip().lower()
        avail = set(ort.get_available_providers())
        cuda_ok = "CUDAExecutionProvider" in avail and os.environ.get("CUDA_VISIBLE_DEVICES") != "" and self._failed_gpu_provider != "CUDAExecutionProvider"
        rocm_ok = "ROCMExecutionProvider" in avail and self._failed_gpu_provider != "ROCMExecutionProvider"
        dml_avail = "DmlExecutionProvider" in avail and self._failed_gpu_provider != "DmlExecutionProvider"
        dml_hw_ok = (not is_windows()) or has_hardware_directml_adapter()
        dml_ok = dml_avail and dml_hw_ok
        if pref == "cpu":
            return ("CPUExecutionProvider",)
        if pref == "cuda":
            return ("CUDAExecutionProvider", "CPUExecutionProvider") if cuda_ok else ("CPUExecutionProvider",)
        if pref == "rocm":
            return ("ROCMExecutionProvider", "CPUExecutionProvider") if rocm_ok else ("CPUExecutionProvider",)
        if pref in {"dml", "directml"}:
            return ("DmlExecutionProvider", "CPUExecutionProvider") if dml_avail else ("CPUExecutionProvider",)
        if cuda_ok:
            return ("CUDAExecutionProvider", "CPUExecutionProvider")
        if rocm_ok:
            return ("ROCMExecutionProvider", "CPUExecutionProvider")
        if dml_ok:
            return ("DmlExecutionProvider", "CPUExecutionProvider")
        return ("CPUExecutionProvider",)

    def _resolve_precision(self) -> str:
        raw = str(env_get(DIFFSINGER_PRECISION_ENV, "auto") or "auto").strip().lower()
        if raw in {"fp16", "float16"}:
            return "fp16"
        return "fp32"

    def _trt_enabled_for(self, providers: tuple[str, ...]) -> bool:
        avail = set(ort.get_available_providers()) if hasattr(ort, "get_available_providers") else set()
        want_trt = str(env_get("BDF_STUDIO_DIFFSINGER_TRT", "0") or "0").strip().lower() in {"1", "true", "yes", "on"}
        return bool(want_trt and providers and providers[0] == "CUDAExecutionProvider" and "TensorrtExecutionProvider" in avail)

    def _build_provider_list(self, providers: tuple[str, ...], *, precision: str | None = None) -> list[Any]:
        entries: list[Any] = []
        eff_prec = precision if precision is not None else self._resolve_precision()
        if self._trt_enabled_for(providers):
            trt_cache = runtime_cache_dir("ort_trt")
            entries.append(
                (
                    "TensorrtExecutionProvider",
                    {
                        "trt_fp16_enable": eff_prec == "fp16",
                        "trt_engine_cache_enable": True,
                        "trt_engine_cache_path": str(trt_cache),
                    },
                )
            )
        for provider in providers:
            if provider == "CUDAExecutionProvider":
                entries.append(
                    (
                        "CUDAExecutionProvider",
                        {
                            "cudnn_conv_algo_search": "HEURISTIC",
                            "do_copy_in_default_stream": "1",
                            "arena_extend_strategy": "kSameAsRequested",
                        },
                    )
                )
            elif provider == "DmlExecutionProvider":
                dml_device_id = preferred_directml_device_id() if is_windows() else None
                if dml_device_id is not None and dml_device_id >= 0:
                    entries.append(("DmlExecutionProvider", {"device_id": dml_device_id}))
                else:
                    entries.append(provider)
            else:
                entries.append(provider)
        return entries

    def _maybe_fp16_model_path(self, resolved: Path, primary_provider: str, precision: str) -> tuple[Path, str]:
        if precision != "fp16" or primary_provider not in {"CUDAExecutionProvider", "TensorrtExecutionProvider", "DmlExecutionProvider"}:
            return resolved, "fp32"
        if resolved.suffix.lower() != ".onnx":
            return resolved, "fp32"
        try:
            import onnx  # type: ignore
            from onnxconverter_common.float16 import convert_float_to_float16  # type: ignore
        except Exception:
            return resolved, "fp32"
        stat = resolved.stat()
        digest = hashlib.sha256(f"{resolved}:{stat.st_mtime_ns}".encode()).hexdigest()[:16]
        cache_dir = runtime_cache_dir("ort_fp16")
        fp16_path = cache_dir / f"{resolved.stem}_{digest}.fp16.onnx"
        if fp16_path.is_file():
            return fp16_path, "fp16"
        try:
            model = onnx.load(str(resolved))
            model_fp16 = convert_float_to_float16(model, keep_io_types=True)
            tmp_out = fp16_path.with_name(f".{fp16_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                onnx.save(model_fp16, str(tmp_out))
                atomic_replace(tmp_out, fp16_path)
            finally:
                tmp_out.unlink(missing_ok=True)
            return fp16_path, "fp16"
        except Exception as exc:
            logger.debug("Skipping DiffSinger FP16 conversion for %s (%s); keeping FP32", resolved.name, exc)
            return resolved, "fp32"

    @staticmethod
    def _io_binding_pref() -> str:
        return str(env_get("BDF_STUDIO_DIFFSINGER_IO_BINDING", "auto") or "auto").strip().lower()

    @staticmethod
    def _session_has_gpu_ep(session: ort.InferenceSession) -> str:
        providers = tuple(session.get_providers()) if hasattr(session, "get_providers") else ()
        for provider in providers:
            if provider in {"CUDAExecutionProvider", "DmlExecutionProvider", "TensorrtExecutionProvider", "ROCMExecutionProvider"}:
                return provider
        return ""

    @staticmethod
    def _session_is_cuda(session: ort.InferenceSession) -> bool:
        providers = tuple(session.get_providers()) if hasattr(session, "get_providers") else ()
        return bool(providers and providers[0] == "CUDAExecutionProvider")

    def _can_gpu_chain(self, producer: ort.InferenceSession, consumer: ort.InferenceSession) -> bool:
        if self._io_binding_pref() in {"0", "false", "no", "off"}:
            return False
        if not (self._session_is_cuda(producer) and self._session_is_cuda(consumer)):
            return False
        return (
            hasattr(producer, "io_binding")
            and hasattr(producer, "run_with_iobinding")
            and hasattr(consumer, "io_binding")
            and hasattr(consumer, "run_with_iobinding")
        )

    def _run_ort_session_cuda_outputs(
        self,
        session: ort.InferenceSession,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        """Run a CUDA ORT session leaving output OrtValues resident in VRAM for zero-copy chaining."""
        binding = session.io_binding()
        keepalive: list[np.ndarray] = []
        for name, val in inputs.items():
            if isinstance(val, np.ndarray):
                contig = np.ascontiguousarray(val)
                keepalive.append(contig)
                binding.bind_cpu_input(name, contig)
            else:
                binding.bind_ortvalue_input(name, val)
        out_names = [o.name for o in session.get_outputs()]
        for out_name in out_names:
            binding.bind_output(out_name, "cuda")
        session.run_with_iobinding(binding)
        return dict(zip(out_names, binding.get_outputs(), strict=False))

    def _run_ort_session_with_ortvalues(
        self,
        session: ort.InferenceSession,
        inputs: dict[str, Any],
    ) -> list[Any]:
        """Run a CUDA ORT session accepting mixed GPU OrtValue and CPU ndarray inputs."""
        binding = session.io_binding()
        keepalive: list[np.ndarray] = []
        for name, val in inputs.items():
            if isinstance(val, np.ndarray):
                contig = np.ascontiguousarray(val)
                keepalive.append(contig)
                binding.bind_cpu_input(name, contig)
            else:
                binding.bind_ortvalue_input(name, val)
        for out_meta in session.get_outputs():
            binding.bind_output(out_meta.name, "cpu")
        session.run_with_iobinding(binding)
        return list(binding.copy_outputs_to_cpu())

    def _run_ort_session(
        self,
        session: ort.InferenceSession,
        inputs: dict[str, Any],
        *,
        model_path: Path | str | None = None,
    ) -> list[Any]:
        """Run an ORT session cleanly, honoring IO Binding preferences and GPU runtime fallback."""
        io_pref = self._io_binding_pref()
        force_bind = io_pref in {"1", "true", "yes", "on"}
        gpu_ep = self._session_has_gpu_ep(session)

        def _execute(target_session: ort.InferenceSession) -> list[Any]:
            if force_bind and hasattr(target_session, "io_binding") and hasattr(target_session, "run_with_iobinding"):
                try:
                    binding = target_session.io_binding()
                    keepalive: list[np.ndarray] = []
                    for name, arr in inputs.items():
                        contig = np.ascontiguousarray(arr)
                        keepalive.append(contig)
                        binding.bind_cpu_input(name, contig)
                    for out_meta in target_session.get_outputs():
                        binding.bind_output(out_meta.name, "cpu")
                    target_session.run_with_iobinding(binding)
                    return list(binding.copy_outputs_to_cpu())
                except Exception:
                    return target_session.run(None, inputs)
            return target_session.run(None, inputs)

        try:
            return _execute(session)
        except Exception as exc:
            if not gpu_ep or model_path is None:
                raise
            resolved_str = str(Path(model_path).expanduser().resolve())
            err_text = exc.__class__.__name__ if isinstance(exc, UnicodeDecodeError) else str(exc)
            logger.warning(
                "DiffSinger %s runtime execution failed on %s (%s); falling back cleanly to CPUExecutionProvider",
                gpu_ep,
                Path(resolved_str).name,
                err_text,
            )
            with self._lock:
                self._cpu_fallback_models.add(resolved_str)
                self._last_fallback_reason = (
                    f"{gpu_ep} runtime execution failed on {Path(resolved_str).name} ({err_text}); "
                    "fell back to CPUExecutionProvider"
                )
                for key in [k for k in self._sessions if k.startswith(resolved_str + "::")]:
                    self._sessions.pop(key, None)
            cpu_sess = self._get_session(model_path, precision_override="fp32", force_cpu_override=True)
            return cpu_sess.run(None, inputs)

    def _make_session_options(self, primary_provider: str) -> ort.SessionOptions:
        opts = ort.SessionOptions()
        raw_threads = str(env_get("BDF_STUDIO_DIFFSINGER_THREADS", "") or "").strip()
        intra = 0
        if raw_threads:
            try:
                val = int(raw_threads)
                if val > 0:
                    intra = max(1, min(32, val))
            except ValueError:
                intra = 0
        if intra <= 0:
            cpus = os.cpu_count() or 4
            intra = max(2, min(8, cpus // 2 if cpus >= 4 else cpus))
        self._intra_op_threads = intra
        opts.intra_op_num_threads = intra
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.enable_cpu_mem_arena = True
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        if primary_provider == "DmlExecutionProvider":
            # Windows DirectML requires sequential execution without memory pattern optimization.
            opts.enable_mem_pattern = False
        else:
            opts.enable_mem_pattern = True
        return opts

    def _touch_cached_sessions(self, paths: list[str]) -> None:
        """Record logical session reuse when skipping predictor execution via cache."""
        with self._lock:
            for path_str in paths:
                if not path_str:
                    continue
                resolved = str(Path(path_str).expanduser().resolve())
                if any(k.startswith(resolved + "::") for k in self._sessions):
                    self._session_hits += 1

    def _get_session(
        self,
        model_path: Path | str,
        *,
        precision_override: str | None = None,
        force_cpu_override: bool = False,
    ) -> ort.InferenceSession:
        resolved = Path(model_path).expanduser().resolve()
        if not resolved.is_file():
            raise EngineUnavailable(f"DiffSinger ONNX model file missing: {resolved}")
        stat = resolved.stat()
        resolved_str = str(resolved)
        use_cpu_only = force_cpu_override or resolved_str in self._cpu_fallback_models
        force_fp32 = use_cpu_only or resolved_str in self._fp32_fallback_models
        providers = ("CPUExecutionProvider",) if use_cpu_only else self._providers()
        requested_prec = "fp32" if force_fp32 else (precision_override or self._resolve_precision())
        want_trt = self._trt_enabled_for(providers)
        cache_key = f"{resolved}::{requested_prec}::{'cpu' if use_cpu_only else 'auto'}::{'trt' if want_trt else 'std'}"
        need_evict = False
        if providers[0] in {"CUDAExecutionProvider", "DmlExecutionProvider", "ROCMExecutionProvider"} and int(getattr(self._vram_local, "depth", 0)) == 0:
            with self._lock:
                existing = self._sessions.get(cache_key)
                existing_req = existing.requested_providers or existing.providers if existing is not None else ()
                need_evict = not (
                    existing is not None
                    and existing.mtime_ns == stat.st_mtime_ns
                    and existing_req == providers
                )
        if need_evict and hasattr(self.vram, "evict_other_engines"):
            if self._vram_method_accepts(self.vram.evict_other_engines, "keep_owner"):
                self.vram.evict_other_engines(keep_family="diffsinger", keep_owner=self._vram_owner_id)
            else:
                self.vram.evict_other_engines(keep_family="diffsinger")
        with self._lock:
            existing = self._sessions.get(cache_key)
            existing_req = existing.requested_providers or existing.providers if existing is not None else ()
            if (
                existing is not None
                and existing.mtime_ns == stat.st_mtime_ns
                and existing_req == providers
            ):
                self._session_hits += 1
                self._active_providers = existing.providers
                if precision_override is None:
                    self._last_precision = existing.precision
                return existing.session
            if providers[0] == "CUDAExecutionProvider":
                preload_ort_cuda_libraries()
            used_providers = providers
            opts = self._make_session_options(providers[0])
            load_path, effective_prec = self._maybe_fp16_model_path(resolved, providers[0], requested_prec)
            provider_entries = self._build_provider_list(providers, precision=requested_prec)

            def _open_session(target_path: Path, entries_override: list[Any] | None = None) -> ort.InferenceSession:
                prov_list = entries_override if entries_override is not None else provider_entries
                try:
                    return ort.InferenceSession(str(target_path), sess_options=opts, providers=prov_list)
                except TypeError:
                    return ort.InferenceSession(str(target_path), sess_options=opts, providers=list(providers))

            try:
                try:
                    session = _open_session(load_path)
                except Exception as fp16_exc:
                    if effective_prec == "fp16" and load_path != resolved:
                        logger.warning(
                            "DiffSinger FP16 model %s failed to load on %s (%s); retrying FP32 on the same provider",
                            resolved.name,
                            providers[0],
                            fp16_exc,
                        )
                        self._last_precision_fallback = "fp32"
                        effective_prec = "fp32"
                        fp32_entries = self._build_provider_list(providers, precision="fp32")
                        session = _open_session(resolved, entries_override=fp32_entries)
                    else:
                        raise
                actual_providers = tuple(session.get_providers()) if hasattr(session, "get_providers") else tuple(providers)
                if providers[0] != "CPUExecutionProvider" and providers[0] not in actual_providers:
                    used_providers = actual_providers or ("CPUExecutionProvider",)
                    if effective_prec == "fp16" and load_path != resolved:
                        self._last_precision_fallback = "fp32"
                        effective_prec = "fp32"
                        fallback_opts = self._make_session_options(used_providers[0])
                        session = ort.InferenceSession(str(resolved), sess_options=fallback_opts, providers=list(used_providers))
                        actual_providers = tuple(session.get_providers()) if hasattr(session, "get_providers") else used_providers
                        used_providers = actual_providers or used_providers
                    reason = (
                        f"{providers[0]} unavailable at runtime (active: {', '.join(used_providers)}); "
                        "check CUDA/cuDNN runtime libraries or DirectML"
                    )
                    logger.warning("DiffSinger %s; falling back cleanly to %s", reason, used_providers)
                    self._failed_gpu_provider = providers[0]
                    self._last_fallback_reason = reason
                else:
                    used_providers = actual_providers or tuple(providers)
                    if used_providers[0] != "CPUExecutionProvider":
                        self._last_fallback_reason = ""
            except Exception as gpu_exc:
                if providers == ("CPUExecutionProvider",):
                    raise
                logger.warning("DiffSinger %s failed (%s); falling back cleanly to CPUExecutionProvider", providers[0], gpu_exc)
                self._failed_gpu_provider = providers[0]
                self._last_fallback_reason = f"{providers[0]} failed: {gpu_exc}"
                used_providers = ("CPUExecutionProvider",)
                effective_prec = "fp32"
                cpu_opts = self._make_session_options("CPUExecutionProvider")
                session = ort.InferenceSession(str(resolved), sess_options=cpu_opts, providers=["CPUExecutionProvider"])
            if precision_override is None:
                self._last_precision = effective_prec
            self._active_providers = used_providers
            self._sessions[cache_key] = _SessionCacheEntry(
                path=cache_key,
                mtime_ns=stat.st_mtime_ns,
                providers=used_providers,
                session=session,
                precision=effective_prec,
                requested_providers=providers,
            )
            return session

    def clear_caches(self) -> None:
        with self._lock:
            self._predictor_cache.clear()
            self._phrase_cache.clear()
            worker = self._worker
        if worker is not None:
            worker.clear_caches()

    def unload(self) -> int:
        with self._lock:
            worker = self._worker
            count = len(self._sessions)
            self._sessions.clear()
            self._predictor_cache.clear()
            self._phrase_cache.clear()
            self._failed_gpu_provider = ""
            self._cpu_fallback_models.clear()
            self._fp32_fallback_models.clear()
            self._active_providers = ()
            self._probed_providers = None
        if worker is not None:
            count += worker.unload()
        if count:
            gc.collect()
        return count

    def status(self) -> dict[str, Any]:
        if self._uses_worker_proxy():
            worker = self._worker
            if worker is not None:
                remote = worker.status()
                if remote is not None:
                    remote["isolated_worker"] = True
                    return remote
            from bdf_studio.core.engine_env import probe_engine_env

            env_ort = probe_engine_env().get("onnxruntime") or {}
            env_providers = list(env_ort.get("providers") or [])
            primary = (
                "CUDAExecutionProvider"
                if "CUDAExecutionProvider" in env_providers
                else ("ROCMExecutionProvider" if "ROCMExecutionProvider" in env_providers else "CPUExecutionProvider")
            )
            pref = str(env_get("BDF_STUDIO_DIFFSINGER_PROVIDER", "auto") or "auto").strip().lower()
            io_pref = str(env_get("BDF_STUDIO_DIFFSINGER_IO_BINDING", "auto") or "auto").strip().lower()
            return {
                "loaded_count": 0,
                "loaded_models": [],
                "session_hits": 0,
                "predictor_cache_hits": 0,
                "phrase_cache_hits": 0,
                "renders_completed": 0,
                "providers": [primary, "CPUExecutionProvider"] if primary != "CPUExecutionProvider" else ["CPUExecutionProvider"],
                "active_provider": primary,
                "available_providers": env_providers,
                "gpu_accelerated": primary in {"CUDAExecutionProvider", "ROCMExecutionProvider"},
                "cuda_gpu_detected": bool(query_cuda_visible_nvidia_gpu() is not None),
                "onnxruntime_package_conflict": bool(env_ort.get("package_conflict")),
                "cpu_fallback_warning": "",
                "provider_preference": pref,
                "precision": self._last_precision,
                "precision_fallback": self._last_precision_fallback,
                "io_binding": io_pref,
                "intra_op_threads": self._intra_op_threads or max(2, min(8, (os.cpu_count() or 4) // 2)),
                "last_fallback_reason": "",
                "voicebanks": len(self.library.list_voicebanks()),
                "vocoders": len(self.library.list_vocoders()),
                "isolated_worker": True,
            }
        with self._lock:
            providers = self._providers()
            if (
                not self._sessions
                and not self._failed_gpu_provider
                and providers
                and providers[0] in {"CUDAExecutionProvider", "DmlExecutionProvider", "ROCMExecutionProvider"}
                and self._probed_providers != providers
            ):
                self._probe_provider_runtime(providers)
                providers = self._providers()
            active = self._active_providers or providers
            loaded = [Path(k.split("::", 1)[0]).name for k in self._sessions]
            available = list(ort.get_available_providers())
            pref = str(env_get("BDF_STUDIO_DIFFSINGER_PROVIDER", "auto") or "auto").strip().lower()
            fallback_reason = self._last_fallback_reason
        gpu_active = any(p in {"CUDAExecutionProvider", "DmlExecutionProvider", "TensorrtExecutionProvider", "ROCMExecutionProvider"} for p in active)
        has_cpu_dist, has_gpu_dist, has_dml_dist = _detect_ort_dists()
        ort_pkg_conflict = (int(has_cpu_dist) + int(has_gpu_dist) + int(has_dml_dist)) > 1
        cuda_gpu_detected = False
        try:
            cuda_gpu_detected = query_cuda_visible_nvidia_gpu() is not None
        except Exception:
            cuda_gpu_detected = False
        cpu_forced = self.force_cpu or env_get("BDF_STUDIO_DIFFSINGER_CPU") == "1" or pref == "cpu"
        cpu_fallback_warning = ""
        if (
            cuda_gpu_detected
            and not cpu_forced
            and "CUDAExecutionProvider" not in available
            and not gpu_active
        ):
            if ort_pkg_conflict:
                cpu_fallback_warning = (
                    "NVIDIA CUDA GPU detected, but CPU onnxruntime is co-installed with onnxruntime-gpu "
                    "and shadowed CUDAExecutionProvider. Run `python scripts/bootstrap_models.py --ensure-ort-gpu`."
                )
            else:
                cpu_fallback_warning = (
                    "NVIDIA CUDA GPU detected, but onnxruntime exposes only CPUExecutionProvider "
                    "(onnxruntime-gpu missing). Run `python scripts/bootstrap_models.py --ensure-ort-gpu`."
                )
        io_pref = str(env_get("BDF_STUDIO_DIFFSINGER_IO_BINDING", "auto") or "auto").strip().lower()
        return {
            "loaded_count": len(loaded),
            "loaded_models": loaded,
            "session_hits": self._session_hits,
            "predictor_cache_hits": self._predictor_cache_hits,
            "phrase_cache_hits": self._phrase_cache_hits,
            "renders_completed": self._renders_completed,
            "providers": list(providers),
            "active_provider": active[0] if active else "CPUExecutionProvider",
            "available_providers": available,
            "gpu_accelerated": gpu_active,
            "cuda_gpu_detected": cuda_gpu_detected,
            "onnxruntime_package_conflict": ort_pkg_conflict,
            "cpu_fallback_warning": cpu_fallback_warning,
            "provider_preference": pref,
            "precision": self._last_precision,
            "precision_fallback": self._last_precision_fallback,
            "io_binding": io_pref,
            "intra_op_threads": self._intra_op_threads or max(2, min(8, (os.cpu_count() or 4) // 2)),
            "last_fallback_reason": fallback_reason,
            "voicebanks": len(self.library.list_voicebanks()),
            "vocoders": len(self.library.list_vocoders()),
        }

    def availability_error(self, voicebank_id: str = "", vocoder_id: str = "", language: str = "") -> str | None:
        try:
            vb = self.library.select_voicebank(voicebank_id=voicebank_id, language=language)
            self.library.resolve_vocoder_for_voicebank(vb, vocoder_id=vocoder_id)
            return None
        except (ValueError, KeyError) as exc:
            return str(exc)

    def _module_config(self, voicebank: DiffSingerVoicebank, module: str) -> dict[str, Any]:
        return dict(voicebank.module_configs.get(module) or {})

    def _speaker_vector(
        self,
        voicebank: DiffSingerVoicebank,
        module: str,
        speaker_mix: dict[str, float] | None,
        hidden_size: int,
    ) -> np.ndarray:
        mod_cfg = self._module_config(voicebank, module)
        names = list(mod_cfg.get("speakers") or voicebank.speakers or [])
        emb_paths = list(mod_cfg.get("speaker_emb_paths") or voicebank.speaker_emb_paths or [])
        if not emb_paths:
            return np.zeros((hidden_size,), dtype=np.float32)

        raw_weights = dict(speaker_mix or {})
        weights: list[float] = []
        if raw_weights:
            for name in names:
                weights.append(max(0.0, float(raw_weights.get(name, 0.0) or 0.0)))
        if not weights or sum(weights) <= 1e-9:
            weights = [1.0] + [0.0] * (len(emb_paths) - 1)
        total_w = sum(weights)
        norm_weights = [w / total_w for w in weights]

        accum = np.zeros((hidden_size,), dtype=np.float32)
        for path, w in zip(emb_paths, norm_weights, strict=False):
            if w <= 0.0:
                continue
            vec = np.fromfile(path, dtype="<f4")
            if len(vec) >= hidden_size:
                accum += float(w) * vec[:hidden_size]
            elif len(vec) > 0:
                accum[:len(vec)] += float(w) * vec
        return accum

    def _build_initial_layout(
        self,
        resolved_notes: list[ResolvedNotePhonemes],
        resources: DsPhonemeResources,
        frame_ms: float,
    ) -> tuple[list[_PaddedSegment], float, list[ResolvedNotePhonemes]]:
        """Lay out phoneme segments with head/tail SP padding and merge '-' extensions cleanly."""
        merged_notes: list[ResolvedNotePhonemes] = []
        note_timelines: list[tuple[float, float, int, bool, str]] = []
        for rn in resolved_notes:
            note_timelines.append((rn.start_ms, rn.end_ms, rn.midi, rn.is_rest or rn.is_extension, rn.note_id))
            if rn.is_extension and merged_notes and not merged_notes[-1].is_rest:
                prev = merged_notes[-1]
                merged_notes[-1] = replace(
                    prev,
                    end_ms=max(prev.end_ms, rn.end_ms),
                    manual_durations_ms=None,
                )
            else:
                merged_notes.append(rn)

        if not merged_notes:
            raise ValueError("No valid notes resolved for DiffSinger")

        first_start = merged_notes[0].start_ms
        # Place pre-vowel consonants slightly before note onset cleanly without crossing 0 or previous note
        per_note_spans: list[tuple[ResolvedNotePhonemes, list[tuple[str, float, float, bool, bool, bool]]]] = []
        prev_occupied_end_ms = -float("inf")
        for rn in merged_notes:
            phones = rn.phonemes
            n_ph = len(phones)
            dur_ms = max(40.0, rn.end_ms - rn.start_ms)
            if rn.manual_durations_ms is not None and rn.manual_first_onset_ms is not None:
                desired_cursor = rn.start_ms + rn.manual_first_onset_ms
                if prev_occupied_end_ms == -float("inf"):
                    cursor = max(0.0, desired_cursor)
                elif desired_cursor < prev_occupied_end_ms:
                    borrow = prev_occupied_end_ms - desired_cursor
                    if per_note_spans and per_note_spans[-1][1]:
                        prev_rn, prev_items = per_note_spans[-1]
                        last_sym, last_s, last_e, last_v, last_g, last_l = prev_items[-1]
                        if not prev_rn.is_rest and not last_l:
                            max_borrow = max(0.0, (last_e - last_s) - max(frame_ms * 2.0, 25.0))
                            actual_borrow = min(borrow, max_borrow)
                            if actual_borrow > 0.0:
                                prev_items[-1] = (last_sym, last_s, last_e - actual_borrow, last_v, last_g, last_l)
                                prev_occupied_end_ms -= actual_borrow
                    cursor = max(desired_cursor, prev_occupied_end_ms)
                else:
                    cursor = desired_cursor
                shift_right = max(0.0, cursor - desired_cursor)
                durs = [max(frame_ms, float(d)) for d in rn.manual_durations_ms]
                if shift_right > 0.0 and durs:
                    # Trim the unborrowed shift from the trailing vowel/segment so subsequent notes do not drift
                    trim_idx = next((i for i in range(len(durs) - 1, -1, -1) if i < len(rn.is_vowel) and rn.is_vowel[i]), len(durs) - 1)
                    durs[trim_idx] = max(frame_ms, durs[trim_idx] - shift_right)
                items = []
                for idx, sym in enumerate(phones):
                    d = durs[idx]
                    items.append((sym, cursor, cursor + d, rn.is_vowel[idx], rn.is_glide[idx], bool(rn.manual_locked)))
                    cursor += d
                prev_occupied_end_ms = cursor
                per_note_spans.append((rn, items))
                continue

            first_v = next((i for i, v in enumerate(rn.is_vowel) if v), 0)
            pre_count = first_v
            coda_idxs = [i for i in range(first_v, n_ph) if not rn.is_vowel[i]]
            vowel_idxs = [i for i in range(first_v, n_ph) if rn.is_vowel[i]]
            coda_each = min(65.0, max(25.0, dur_ms * 0.08))
            if coda_idxs and coda_each * len(coda_idxs) > dur_ms * 0.35:
                coda_each = (dur_ms * 0.35) / len(coda_idxs)
            pre_each = 45.0
            total_pre = pre_each * pre_count
            pre_in_note = False
            if pre_count > 0:
                floor_ms = max(0.0, prev_occupied_end_ms) if prev_occupied_end_ms > -float("inf") else 0.0
                available_gap = max(0.0, rn.start_ms - floor_ms)
                desired_pre = min(total_pre, 90.0)
                if available_gap < desired_pre and per_note_spans and per_note_spans[-1][1]:
                    prev_rn, prev_items = per_note_spans[-1]
                    if not prev_rn.is_rest and not prev_items[-1][5]:
                        last_sym, last_s, last_e, last_v, last_g, last_l = prev_items[-1]
                        prev_dur = last_e - last_s
                        max_borrow = max(0.0, min(prev_dur * 0.45, prev_dur - max(frame_ms * 2.0, 30.0)))
                        borrow = min(desired_pre - available_gap, max_borrow)
                        if borrow > 0.0:
                            prev_items[-1] = (last_sym, last_s, last_e - borrow, last_v, last_g, last_l)
                            prev_occupied_end_ms = last_e - borrow
                            available_gap += borrow
                total_pre = min(desired_pre, available_gap)
                if total_pre < pre_count * frame_ms:
                    pre_in_note = True
                    pre_each = min(45.0, max(frame_ms, (dur_ms * 0.20) / pre_count))
                else:
                    pre_each = total_pre / max(1, pre_count)

            reserved_in_note_pre = (pre_each * pre_count) if pre_in_note else 0.0
            vowel_total = max(frame_ms, dur_ms - reserved_in_note_pre - coda_each * len(coda_idxs))
            vowel_each = vowel_total / max(1, len(vowel_idxs))

            items = []
            cursor = rn.start_ms if pre_in_note else (rn.start_ms - (pre_each * pre_count))
            for idx, sym in enumerate(phones):
                if idx < first_v:
                    d = pre_each
                elif rn.is_vowel[idx]:
                    d = vowel_each
                else:
                    d = coda_each
                d = max(frame_ms, d)
                items.append((sym, cursor, cursor + d, rn.is_vowel[idx], rn.is_glide[idx], False))
                cursor += d
            # Anchor final coda/vowel flush to note end
            if items and not rn.manual_durations_ms:
                last_sym, ls, _le, lv, lg, lm = items[-1]
                items[-1] = (last_sym, ls, max(ls + frame_ms, rn.end_ms), lv, lg, lm)
            prev_occupied_end_ms = items[-1][2] if items else rn.end_ms
            per_note_spans.append((rn, items))

        origin_ms = min(items[0][1] for _, items in per_note_spans) - HEAD_FRAMES * frame_ms
        segments: list[_PaddedSegment] = []
        sp_lang = resources.language_id("SP")
        segments.append(
            _PaddedSegment(
                phoneme="SP",
                duration_ms=HEAD_FRAMES * frame_ms,
                duration_frames=HEAD_FRAMES,
                start_ms=origin_ms,
                end_ms=origin_ms + HEAD_FRAMES * frame_ms,
                note_index=-1,
                midi=merged_notes[0].midi,
                lang_id=sp_lang,
                is_vowel=True,
                is_glide=False,
                is_rest=True,
            )
        )
        cursor_ms = origin_ms + HEAD_FRAMES * frame_ms
        for rn, items in per_note_spans:
            for sym, s_ms, e_ms, is_v, is_g, locked in items:
                if s_ms > cursor_ms + frame_ms * 0.5:
                    gap_ms = s_ms - cursor_ms
                    segments.append(
                        _PaddedSegment(
                            phoneme="SP",
                            duration_ms=gap_ms,
                            duration_frames=1,
                            start_ms=cursor_ms,
                            end_ms=s_ms,
                            note_index=-1,
                            midi=rn.midi,
                            lang_id=sp_lang,
                            is_vowel=True,
                            is_glide=False,
                            is_rest=True,
                        )
                    )
                    cursor_ms = s_ms
                adj_s = cursor_ms if s_ms < cursor_ms else s_ms
                adj_e = max(adj_s + frame_ms, e_ms)
                segments.append(
                    _PaddedSegment(
                        phoneme=sym,
                        duration_ms=adj_e - adj_s,
                        duration_frames=1,
                        start_ms=adj_s,
                        end_ms=adj_e,
                        note_index=rn.note_index,
                        midi=rn.midi,
                        lang_id=resources.language_id(sym),
                        is_vowel=is_v,
                        is_glide=is_g,
                        is_rest=rn.is_rest,
                        note_id=rn.note_id,
                        manual_locked=locked,
                    )
                )
                cursor_ms = adj_e
        segments.append(
            _PaddedSegment(
                phoneme="SP",
                duration_ms=TAIL_FRAMES * frame_ms,
                duration_frames=TAIL_FRAMES,
                start_ms=cursor_ms,
                end_ms=cursor_ms + TAIL_FRAMES * frame_ms,
                note_index=-1,
                midi=merged_notes[-1].midi,
                lang_id=sp_lang,
                is_vowel=True,
                is_glide=False,
                is_rest=True,
            )
        )

        durs_ms = [seg.duration_ms for seg in segments]
        durs_frames = _durations_ms_to_frames(durs_ms, frame_ms)
        for seg, df in zip(segments, durs_frames, strict=False):
            seg.duration_frames = max(1, int(df))
        # Preserve head and tail frame padding cleanly
        segments[0].duration_frames = HEAD_FRAMES
        segments[-1].duration_frames = TAIL_FRAMES
        _ = first_start
        return segments, origin_ms, resolved_notes

    def _refine_durations_with_dur_model(
        self,
        voicebank: DiffSingerVoicebank,
        resources: DsPhonemeResources,
        segments: list[_PaddedSegment],
        frame_ms: float,
        speaker_mix: dict[str, float] | None,
    ) -> list[_PaddedSegment]:
        if not (voicebank.has_dur and voicebank.has_linguistic):
            return segments
        dur_cfg = self._module_config(voicebank, "dur")
        dur_raw = dict(dur_cfg.get("raw_config") or voicebank.raw_config)
        dur_phonemes_path = str(dur_cfg.get("phonemes_path") or voicebank.phonemes_path)
        dur_res = (
            load_voicebank_phoneme_resources(voicebank, dur_phonemes_path)
            if dur_phonemes_path != voicebank.phonemes_path
            else resources
        )
        ling_path = str(dur_cfg.get("linguistic_path") or voicebank.linguistic_path)
        dur_path = str(dur_cfg.get("model_path") or voicebank.dur_path)
        ling_sess = self._get_session(ling_path)
        dur_sess = self._get_session(dur_path)

        tokens = np.array([[int(dur_res.phoneme_to_id.get(seg.phoneme, dur_res.phoneme_to_id.get("SP", 0))) for seg in segments]], dtype=np.int64)
        ph_dur = [int(seg.duration_frames) for seg in segments]
        word_div, word_dur = _build_word_div_and_dur(segments, ph_dur)
        ling_inputs: dict[str, Any] = {"tokens": tokens}
        l_names = _session_input_names(ling_sess)
        if "word_div" in l_names:
            ling_inputs["word_div"] = word_div
        if "word_dur" in l_names:
            ling_inputs["word_dur"] = word_dur
        if "ph_dur" in l_names:
            ling_inputs["ph_dur"] = np.array([ph_dur], dtype=np.int64)
        if "languages" in l_names:
            ling_inputs["languages"] = np.array([[int(dur_res.language_id(seg.phoneme)) for seg in segments]], dtype=np.int64)
        chain_gpu = self._can_gpu_chain(ling_sess, dur_sess)
        dur_pred: np.ndarray | None = None
        if chain_gpu:
            try:
                gpu_out = self._run_ort_session_cuda_outputs(ling_sess, ling_inputs)
                enc_val = gpu_out["encoder_out"]
                enc_shape = enc_val.shape()
                hidden = int(dur_raw.get("hidden_size", voicebank.raw_config.get("hidden_size", enc_shape[-1])) or enc_shape[-1])
                d_names = _session_input_names(dur_sess)
                dur_inputs: dict[str, Any] = {
                    "encoder_out": enc_val,
                    "x_masks": gpu_out.get("x_masks", np.ones_like(tokens, dtype=bool)),
                    "ph_midi": np.array([[int(seg.midi) for seg in segments]], dtype=np.int64),
                }
                if "word_div" in d_names:
                    dur_inputs["word_div"] = word_div
                if "word_dur" in d_names:
                    dur_inputs["word_dur"] = word_dur
                if "spk_embed" in d_names:
                    vec = self._speaker_vector(voicebank, "dur", speaker_mix, hidden)
                    dur_inputs["spk_embed"] = np.broadcast_to(vec, (1, len(segments), hidden)).copy()
                dur_pred = self._run_ort_session_with_ortvalues(dur_sess, dur_inputs)[0].reshape(-1)
            except Exception:
                dur_pred = None
        if dur_pred is None:
            ling_out = self._run_ort_session(ling_sess, ling_inputs, model_path=ling_path)
            out_names = [o.name for o in ling_sess.get_outputs()]
            out_map = dict(zip(out_names, ling_out, strict=False))
            encoder_out = out_map["encoder_out"]
            x_masks = out_map.get("x_masks", np.ones_like(tokens, dtype=bool))

            hidden = int(dur_raw.get("hidden_size", voicebank.raw_config.get("hidden_size", encoder_out.shape[-1])) or encoder_out.shape[-1])
            d_names = _session_input_names(dur_sess)
            dur_inputs = {
                "encoder_out": encoder_out,
                "x_masks": x_masks,
                "ph_midi": np.array([[int(seg.midi) for seg in segments]], dtype=np.int64),
            }
            if "word_div" in d_names:
                dur_inputs["word_div"] = word_div
            if "word_dur" in d_names:
                dur_inputs["word_dur"] = word_dur
            if "spk_embed" in d_names:
                vec = self._speaker_vector(voicebank, "dur", speaker_mix, hidden)
                dur_inputs["spk_embed"] = np.broadcast_to(vec, (1, len(segments), hidden)).copy()

            dur_pred = self._run_ort_session(dur_sess, dur_inputs, model_path=dur_path)[0].reshape(-1)
        if len(dur_pred) != len(segments):
            return segments

        # Apply predicted onset/vowel/coda ratios per note group (preserving manual-edited notes)
        groups: list[tuple[int, int]] = []
        i = 1
        while i < len(segments) - 1:
            if segments[i].note_index < 0:
                i += 1
                continue
            j = i + 1
            while j < len(segments) - 1 and segments[j].note_index == segments[i].note_index:
                j += 1
            groups.append((i, j))
            i = j

        for s_idx, e_idx in groups:
            if any(segments[k].manual_locked for k in range(s_idx, e_idx)):
                continue
            target_frames = max(1, sum(segments[k].duration_frames for k in range(s_idx, e_idx)))
            pred_slice = [
                float(v) if (math.isfinite(float(v)) and float(v) >= 0.5) else 0.5
                for v in (dur_pred[k] for k in range(s_idx, e_idx))
            ]
            total_pred = sum(pred_slice)
            if total_pred <= 0:
                continue
            scaled = [max(1, int(round(p / total_pred * target_frames))) for p in pred_slice]
            scaled = _fit_duration_sum(scaled, target_frames)
            for offset_k, k in enumerate(range(s_idx, e_idx)):
                segments[k].duration_frames = max(1, int(scaled[offset_k]))

        # Recompute continuous ms boundaries from integer frame durations
        cursor = segments[0].start_ms
        for seg in segments:
            seg.start_ms = cursor
            seg.duration_ms = float(seg.duration_frames) * frame_ms
            seg.end_ms = cursor + seg.duration_ms
            cursor = seg.end_ms
        return segments

    def _build_note_timeline(
        self,
        resolved_notes: list[ResolvedNotePhonemes],
        origin_ms: float,
        frame_ms: float,
        total_frames: int,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        end_total_ms = origin_ms + total_frames * frame_ms
        note_dur_ms: list[float] = []
        note_midi_l: list[float] = []
        note_rest_l: list[bool] = []

        cursor_ms = origin_ms
        for rn in resolved_notes:
            gap = rn.start_ms - cursor_ms
            if gap > frame_ms * 0.25:
                note_dur_ms.append(gap)
                note_midi_l.append(float(rn.midi))
                note_rest_l.append(True)
                cursor_ms = rn.start_ms
            dur = max(0.0, rn.end_ms - cursor_ms)
            if dur > 0.0:
                note_dur_ms.append(dur)
                note_midi_l.append(float(rn.midi))
                note_rest_l.append(bool(rn.is_rest and not rn.is_extension))
                cursor_ms += dur

        tail_gap = max(0.0, end_total_ms - cursor_ms)
        if tail_gap > 0.0 or not note_dur_ms:
            note_dur_ms.append(max(frame_ms, tail_gap))
            note_midi_l.append(float(resolved_notes[-1].midi))
            note_rest_l.append(True)

        # Propagate nearest sung note pitch into rests cleanly (matches DiffSingerUtils)
        non_rest = [i for i, r in enumerate(note_rest_l) if not r]
        if not non_rest:
            note_midi_l = [60.0] * len(note_midi_l)
        else:
            for idx in range(len(note_rest_l)):
                if note_rest_l[idx]:
                    nearest = min(non_rest, key=lambda nidx: abs(nidx - idx))
                    note_midi_l[idx] = note_midi_l[nearest]

        note_dur_frames = _fit_duration_sum(_durations_ms_to_frames(note_dur_ms, frame_ms), total_frames)
        # Merge zero-frame rest entries so note_dur > 0
        clean_dur: list[int] = []
        clean_midi: list[float] = []
        clean_rest: list[bool] = []
        for d, m, r in zip(note_dur_frames, note_midi_l, note_rest_l, strict=False):
            if d > 0:
                clean_dur.append(int(d))
                clean_midi.append(float(m))
                clean_rest.append(bool(r))
        if not clean_dur:
            clean_dur = [total_frames]
            clean_midi = [float(resolved_notes[0].midi)]
            clean_rest = [False]
        elif sum(clean_dur) != total_frames:
            clean_dur = _fit_duration_sum(clean_dur, total_frames)

        return (
            np.array([clean_dur], dtype=np.int64),
            np.array([clean_midi], dtype=np.float32),
            np.array([clean_rest], dtype=bool),
        )

    def _predict_pitch_curve(
        self,
        voicebank: DiffSingerVoicebank,
        resources: DsPhonemeResources,
        segments: list[_PaddedSegment],
        resolved_notes: list[ResolvedNotePhonemes],
        origin_ms: float,
        frame_ms: float,
        total_frames: int,
        steps: int,
        speaker_mix: dict[str, float] | None,
    ) -> np.ndarray:
        note_dur, note_midi, note_rest = self._build_note_timeline(resolved_notes, origin_ms, frame_ms, total_frames)
        deterministic_midi = np.repeat(note_midi[0], note_dur[0]).astype(np.float32)

        if not voicebank.has_pitch:
            return deterministic_midi

        pitch_cfg = self._module_config(voicebank, "pitch")
        pitch_raw = dict(pitch_cfg.get("raw_config") or voicebank.raw_config)
        pitch_phonemes_path = str(pitch_cfg.get("phonemes_path") or voicebank.phonemes_path)
        pitch_res = (
            load_voicebank_phoneme_resources(voicebank, pitch_phonemes_path)
            if pitch_phonemes_path != voicebank.phonemes_path
            else resources
        )
        ling_path = str(pitch_cfg.get("linguistic_path") or voicebank.linguistic_path)
        pitch_path = str(pitch_cfg.get("model_path") or voicebank.pitch_path)
        ling_sess = self._get_session(ling_path)
        pitch_sess = self._get_session(pitch_path)

        tokens = np.array([[int(pitch_res.phoneme_to_id.get(seg.phoneme, pitch_res.phoneme_to_id.get("SP", 0))) for seg in segments]], dtype=np.int64)
        ph_dur_list = [int(seg.duration_frames) for seg in segments]
        ph_dur = np.array([ph_dur_list], dtype=np.int64)
        word_div, word_dur = _build_word_div_and_dur(segments, ph_dur_list)
        l_names = _session_input_names(ling_sess)
        ling_inputs: dict[str, Any] = {"tokens": tokens}
        if "word_div" in l_names:
            ling_inputs["word_div"] = word_div
        if "word_dur" in l_names:
            ling_inputs["word_dur"] = word_dur
        if "ph_dur" in l_names:
            ling_inputs["ph_dur"] = ph_dur
        if "languages" in l_names:
            ling_inputs["languages"] = np.array([[int(pitch_res.language_id(seg.phoneme)) for seg in segments]], dtype=np.int64)

        def _build_pitch_inputs(enc_val: Any, enc_hidden: int) -> dict[str, Any]:
            p_names = _session_input_names(pitch_sess)
            p_in: dict[str, Any] = {
                "encoder_out": enc_val,
                "ph_dur": ph_dur,
                "note_midi": note_midi,
                "note_dur": note_dur,
                "pitch": np.full((1, total_frames), 60.0, dtype=np.float32),
                "retake": np.ones((1, total_frames), dtype=bool),
            }
            if "expr" in p_names:
                p_in["expr"] = np.ones((1, total_frames), dtype=np.float32)
            if "note_rest" in p_names:
                p_in["note_rest"] = note_rest
            if "spk_embed" in p_names:
                vec = self._speaker_vector(voicebank, "pitch", speaker_mix, enc_hidden)
                p_in["spk_embed"] = np.broadcast_to(vec, (1, total_frames, enc_hidden)).copy()
            continuous = bool(pitch_raw.get("use_continuous_acceleration", pitch_raw.get("useContinuousAcceleration", True)))
            if continuous:
                if "steps" in p_names:
                    p_in["steps"] = _pack_scalar_or_1d(pitch_sess, "steps", max(1, int(steps)), np.int64)
                if "depth" in p_names:
                    p_in["depth"] = _pack_scalar_or_1d(pitch_sess, "depth", 1.0, np.float32)
            else:
                speedup, depth_int = _discrete_speedup_and_depth(steps, 1.0, use_variable_depth=False)
                if "speedup" in p_names:
                    p_in["speedup"] = _pack_scalar_or_1d(pitch_sess, "speedup", speedup, np.int64)
                if depth_int is not None and "depth" in p_names:
                    p_in["depth"] = _pack_scalar_or_1d(pitch_sess, "depth", depth_int, np.int64)
            return p_in

        pitch_pred: np.ndarray | None = None
        if self._can_gpu_chain(ling_sess, pitch_sess):
            try:
                gpu_out = self._run_ort_session_cuda_outputs(ling_sess, ling_inputs)
                enc_val = gpu_out["encoder_out"]
                hidden = int(pitch_raw.get("hidden_size", voicebank.raw_config.get("hidden_size", enc_val.shape()[-1])) or enc_val.shape()[-1])
                pitch_pred = self._run_ort_session_with_ortvalues(pitch_sess, _build_pitch_inputs(enc_val, hidden))[0].reshape(-1).astype(np.float32)
            except Exception:
                pitch_pred = None
        if pitch_pred is None:
            ling_out = dict(zip([o.name for o in ling_sess.get_outputs()], self._run_ort_session(ling_sess, ling_inputs, model_path=ling_path), strict=False))
            encoder_out = ling_out["encoder_out"]
            hidden = int(pitch_raw.get("hidden_size", voicebank.raw_config.get("hidden_size", encoder_out.shape[-1])) or encoder_out.shape[-1])
            pitch_pred = self._run_ort_session(pitch_sess, _build_pitch_inputs(encoder_out, hidden), model_path=pitch_path)[0].reshape(-1).astype(np.float32)
        if len(pitch_pred) != total_frames or not np.isfinite(pitch_pred).all():
            if len(pitch_pred) == total_frames:
                logger.warning("DiffSinger pitch predictor produced non-finite values; falling back to deterministic MIDI curve")
            return deterministic_midi
        return pitch_pred

    def _predict_variance(
        self,
        voicebank: DiffSingerVoicebank,
        resources: DsPhonemeResources,
        segments: list[_PaddedSegment],
        pitch_midi_frames: np.ndarray,
        total_frames: int,
        steps: int,
        speaker_mix: dict[str, float] | None,
    ) -> dict[str, np.ndarray]:
        if not voicebank.has_variance:
            return {}
        var_cfg = self._module_config(voicebank, "variance")
        var_raw = dict(var_cfg.get("raw_config") or voicebank.raw_config)
        var_phonemes_path = str(var_cfg.get("phonemes_path") or voicebank.phonemes_path)
        var_res = (
            load_voicebank_phoneme_resources(voicebank, var_phonemes_path)
            if var_phonemes_path != voicebank.phonemes_path
            else resources
        )
        ling_path = str(var_cfg.get("linguistic_path") or voicebank.linguistic_path)
        var_path = str(var_cfg.get("model_path") or voicebank.variance_path)
        ling_sess = self._get_session(ling_path)
        var_sess = self._get_session(var_path)

        tokens = np.array([[int(var_res.phoneme_to_id.get(seg.phoneme, var_res.phoneme_to_id.get("SP", 0))) for seg in segments]], dtype=np.int64)
        ph_dur_list = [int(seg.duration_frames) for seg in segments]
        ph_dur = np.array([ph_dur_list], dtype=np.int64)
        word_div, word_dur = _build_word_div_and_dur(segments, ph_dur_list)
        l_names = _session_input_names(ling_sess)
        ling_inputs: dict[str, Any] = {"tokens": tokens}
        if "word_div" in l_names:
            ling_inputs["word_div"] = word_div
        if "word_dur" in l_names:
            ling_inputs["word_dur"] = word_dur
        if "ph_dur" in l_names:
            ling_inputs["ph_dur"] = ph_dur
        if "languages" in l_names:
            ling_inputs["languages"] = np.array([[int(var_res.language_id(seg.phoneme)) for seg in segments]], dtype=np.int64)

        def _build_var_inputs(enc_val: Any, enc_hidden: int) -> dict[str, Any]:
            v_names = _session_input_names(var_sess)
            v_shapes = _session_input_shapes(var_sess)
            v_in: dict[str, Any] = {
                "encoder_out": enc_val,
                "ph_dur": ph_dur,
                "pitch": pitch_midi_frames.reshape(1, total_frames).astype(np.float32),
            }
            active_vars: list[str] = []
            for chan in ("energy", "breathiness", "voicing", "tension"):
                if chan in v_names:
                    v_in[chan] = np.zeros((1, total_frames), dtype=np.float32)
                    active_vars.append(chan)
            if "retake" in v_names:
                retake_shape = v_shapes.get("retake", [])
                n_ch = int(retake_shape[-1]) if len(retake_shape) == 3 and isinstance(retake_shape[-1], int) else max(1, len(active_vars))
                v_in["retake"] = np.ones((1, total_frames, n_ch), dtype=bool)
            if "spk_embed" in v_names:
                vec = self._speaker_vector(voicebank, "variance", speaker_mix, enc_hidden)
                v_in["spk_embed"] = np.broadcast_to(vec, (1, total_frames, enc_hidden)).copy()
            continuous = bool(var_raw.get("use_continuous_acceleration", var_raw.get("useContinuousAcceleration", True)))
            if continuous and "steps" in v_names:
                v_in["steps"] = _pack_scalar_or_1d(var_sess, "steps", max(1, int(steps)), np.int64)
            elif "speedup" in v_names:
                speedup, _ = _discrete_speedup_and_depth(steps, 1.0, use_variable_depth=False)
                v_in["speedup"] = _pack_scalar_or_1d(var_sess, "speedup", speedup, np.int64)
            return v_in

        out_names = [o.name for o in var_sess.get_outputs()]
        out_vals: list[Any] | None = None
        if self._can_gpu_chain(ling_sess, var_sess):
            try:
                gpu_out = self._run_ort_session_cuda_outputs(ling_sess, ling_inputs)
                enc_val = gpu_out["encoder_out"]
                hidden = int(var_raw.get("hidden_size", voicebank.raw_config.get("hidden_size", enc_val.shape()[-1])) or enc_val.shape()[-1])
                out_vals = self._run_ort_session_with_ortvalues(var_sess, _build_var_inputs(enc_val, hidden))
            except Exception:
                out_vals = None
        if out_vals is None:
            ling_out = dict(zip([o.name for o in ling_sess.get_outputs()], self._run_ort_session(ling_sess, ling_inputs, model_path=ling_path), strict=False))
            encoder_out = ling_out["encoder_out"]
            hidden = int(var_raw.get("hidden_size", voicebank.raw_config.get("hidden_size", encoder_out.shape[-1])) or encoder_out.shape[-1])
            out_vals = self._run_ort_session(var_sess, _build_var_inputs(encoder_out, hidden), model_path=var_path)
        preds: dict[str, np.ndarray] = {}
        for o_name, val in zip(out_names, out_vals, strict=False):
            key = o_name.replace("_pred", "")
            arr = np.asarray(val, dtype=np.float32).reshape(-1)
            if not np.isfinite(arr).all():
                logger.warning("DiffSinger variance predictor output '%s' contained non-finite values; dropping channel", key)
                continue
            preds[key] = arr
        return preds

    def _apply_note_pitch_modulation(
        self,
        project: Project,
        track: Track,
        origin_ms: float,
        frame_ms: float,
        total_frames: int,
        pred_midi: np.ndarray,
        notes_override: list[Any] | None = None,
    ) -> np.ndarray:
        """Scale DiffSinger AI pitch contour deviations around written note pitches via Moderation/Modulation."""
        raw_notes = track.active_vocal_notes() if notes_override is None else notes_override
        notes = sorted(raw_notes, key=lambda n: (n.start_ticks, n.pitch, n.id))
        note_spans = [
            (n, float(project.ticks_to_seconds(n.start_ticks) * 1000.0), float(project.ticks_to_seconds(n.end_ticks) * 1000.0))
            for n in notes
        ]
        out = pred_midi.astype(np.float32).copy()
        for i in range(min(total_frames, len(out))):
            abs_ms = origin_ms + i * frame_ms
            for note, ns, ne in note_spans:
                if ns <= abs_ms <= ne:
                    mod = max(0.0, min(2.0, float(getattr(note, "pitch_modulation", 1.0))))
                    if abs(mod - 1.0) > 1e-6:
                        base_pitch = float(note.pitch)
                        out[i] = base_pitch + mod * (float(out[i]) - base_pitch)
                    break
        return out

    def _compose_expression_pitch(
        self,
        project: Project,
        track: Track,
        origin_ms: float,
        frame_ms: float,
        total_frames: int,
        predicted_midi: np.ndarray,
        resolved_notes: list[ResolvedNotePhonemes],
        notes_override: list[Any] | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Combine predicted AI pitch with Modulation scaling, user bends/vibrato & pitch shifts."""
        raw_notes = track.active_vocal_notes() if notes_override is None else notes_override
        notes = sorted(raw_notes, key=lambda n: (n.start_ticks, n.pitch, n.id))
        control_mode = getattr(track, "vocal_control_mode", "auto") or "auto"
        frame_midis = predicted_midi.copy()
        if control_mode == "melody":
            # Piecewise smooth target line from score notes (non-extension)
            for i in range(total_frames):
                t_ms = origin_ms + i * frame_ms
                active = next((rn for rn in resolved_notes if rn.start_ms <= t_ms <= rn.end_ms and not rn.is_rest), None)
                if active is not None:
                    frame_midis[i] = float(active.midi)
        else:
            frame_midis = self._apply_note_pitch_modulation(
                project,
                track,
                origin_ms,
                frame_ms,
                total_frames,
                frame_midis,
                notes_override=notes,
            )

        note_by_id = {n.id: n for n in notes}
        note_spans = [
            (n, float(project.ticks_to_seconds(n.start_ticks) * 1000.0), float(project.ticks_to_seconds(n.end_ticks) * 1000.0))
            for n in notes
        ]
        pitch_auto = track.active_vocal_lane("pitch_cents", copy_points=False)
        compiled_pitch = CompiledPitchEnvelope(pitch_auto) if pitch_auto else None

        for i in range(total_frames):
            abs_ms = origin_ms + i * frame_ms
            abs_s = abs_ms / 1000.0
            abs_tick = project.seconds_to_ticks_float(max(0.0, abs_s)) if abs_s >= 0 else 0.0
            active_note = None
            active_start_ms = 0.0
            active_end_ms = 0.0
            for n, ns, ne in note_spans:
                if ns <= abs_ms <= ne:
                    active_note = n
                    active_start_ms = ns
                    active_end_ms = ne
                    break
            extra_cents = 0.0
            if active_note is not None:
                extra_cents += note_expression_cents(active_note, abs_ms - active_start_ms, max(1.0, active_end_ms - active_start_ms))
            if compiled_pitch is not None and not compiled_pitch.empty:
                ref_pitch = float(active_note.pitch) if active_note is not None else float(frame_midis[i])
                auto_cents_arr, voiced_arr = compiled_pitch.evaluate_array([abs_tick], ref_pitch)
                auto_cents = float(auto_cents_arr[0])
                voiced = bool(voiced_arr[0])
                is_abs_frame = bool(compiled_pitch.is_absolute_at([abs_tick])[0])
                if not voiced:
                    frame_midis[i] += extra_cents / 100.0
                elif control_mode == "melody" or (is_abs_frame and control_mode == "auto" and active_note is not None):
                    frame_midis[i] = ref_pitch + (auto_cents + extra_cents) / 100.0
                else:
                    frame_midis[i] += (auto_cents + extra_cents) / 100.0
            else:
                frame_midis[i] += extra_cents / 100.0

        _ = note_by_id
        frame_midis = np.clip(frame_midis, 24.0, 108.0).astype(np.float32)
        base_f0 = np.array([midi_to_hz(float(m)) for m in frame_midis], dtype=np.float32)
        return frame_midis, base_f0

    def _predictor_cache_key(
        self,
        vb: DiffSingerVoicebank,
        segments: list[_PaddedSegment],
        resolved_notes: list[ResolvedNotePhonemes],
        origin_ms: float,
        steps: int,
        speaker_mix: dict[str, float],
    ) -> str:
        vb_mtime = 0
        for p in (vb.linguistic_path, vb.dur_path, vb.pitch_path):
            if p:
                try:
                    vb_mtime = max(vb_mtime, Path(p).stat().st_mtime_ns)
                except OSError:
                    pass
        seg_sig = [(s.phoneme, int(s.duration_frames), int(s.midi), bool(s.is_rest), bool(s.manual_locked)) for s in segments]
        note_sig = [
            (
                round(rn.start_ms - origin_ms, 2),
                round(rn.end_ms - origin_ms, 2),
                int(rn.midi),
                bool(rn.is_rest),
                bool(rn.is_extension),
            )
            for rn in resolved_notes
        ]
        payload = json.dumps(
            {
                "vb": vb.id,
                "mtime": vb_mtime,
                "segs": seg_sig,
                "notes": note_sig,
                "steps": int(steps),
                "mix": sorted(speaker_mix.items()),
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:32]

    def _run_predictors_cached(
        self,
        vb: DiffSingerVoicebank,
        resources: DsPhonemeResources,
        segments: list[_PaddedSegment],
        resolved_notes: list[ResolvedNotePhonemes],
        origin_ms: float,
        frame_ms: float,
        steps: int,
        speaker_mix: dict[str, float],
    ) -> tuple[list[_PaddedSegment], np.ndarray, float, float, bool]:
        key = self._predictor_cache_key(vb, segments, resolved_notes, origin_ms, steps, speaker_mix)
        with self._lock:
            cached = self._predictor_cache.get(key)
            if cached is not None:
                cached_durs, cached_midi = cached
                if len(cached_durs) == len(segments):
                    self._predictor_cache.move_to_end(key)
                    self._predictor_cache_hits += 1
                    cursor = segments[0].start_ms
                    for seg, dur_frames in zip(segments, cached_durs, strict=False):
                        seg.duration_frames = int(dur_frames)
                        seg.start_ms = cursor
                        seg.duration_ms = float(dur_frames) * frame_ms
                        seg.end_ms = cursor + seg.duration_ms
                        cursor = seg.end_ms
                    self._touch_cached_sessions([vb.linguistic_path, vb.dur_path, vb.pitch_path])
                    return segments, cached_midi.copy(), 0.0, 0.0, True

        dur_t0 = time.perf_counter()
        segments = self._refine_durations_with_dur_model(vb, resources, segments, frame_ms, speaker_mix)
        dur_ms = round((time.perf_counter() - dur_t0) * 1000.0, 2)
        total_frames = sum(seg.duration_frames for seg in segments)
        pitch_t0 = time.perf_counter()
        pred_midi = self._predict_pitch_curve(
            vb, resources, segments, resolved_notes, origin_ms, frame_ms, total_frames, steps, speaker_mix
        )
        pitch_ms = round((time.perf_counter() - pitch_t0) * 1000.0, 2)
        with self._lock:
            self._predictor_cache[key] = ([int(seg.duration_frames) for seg in segments], pred_midi.copy())
            self._predictor_cache.move_to_end(key)
            while len(self._predictor_cache) > _MAX_PREDICTOR_CACHE:
                self._predictor_cache.popitem(last=False)
        return segments, pred_midi, dur_ms, pitch_ms, False

    def predict_pitch_and_duration(
        self,
        project: Project,
        track: Track,
        *,
        voicebank_id: str = "",
        steps: int = 12,
        vram_timeout_s: float | None = 5.0,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, Any]:
        """Run linguistic + dur + pitch ONNX predictors without running full acoustic diffusion."""
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("cancelled before DiffSinger pitch prediction")
        if self._uses_worker_proxy():
            with self._acquire_vram(cancellation=cancellation, timeout_s=vram_timeout_s, force_gpu=True):
                return self._get_worker().predict_pitch_and_duration(
                    project,
                    track,
                    voicebank_id=voicebank_id,
                    steps=steps,
                    cancellation=cancellation,
                )
        notes = track.active_vocal_notes()
        if not notes:
            raise ValueError("Track has no vocal notes to predict AI pitch")
        lang_hint = getattr(track, "diffsinger_language", "") or track.language
        vb = self.library.select_voicebank(
            voicebank_id=voicebank_id or getattr(track, "diffsinger_voicebank_id", ""),
            language=lang_hint,
        )
        resources = load_voicebank_phoneme_resources(vb)
        frame_ms = 1000.0 * float(vb.mel_spec.hop_size) / float(vb.mel_spec.sample_rate)
        raw_mix = dict(getattr(track, "diffsinger_speaker_mix", {}) or {})
        speaker_mix = validate_speaker_mix(vb, raw_mix) if raw_mix else {}

        phrases = self._split_notes_into_phrases(project, notes)
        times: list[float] = []
        f0_hz: list[float] = []
        midi_out: list[float] = []
        phoneme_timings: list[dict[str, Any]] = []
        with self._acquire_vram(cancellation=cancellation, timeout_s=vram_timeout_s):
            for phrase_notes in phrases:
                if cancellation is not None and cancellation.cancelled:
                    raise JobCancelled("cancelled during DiffSinger pitch prediction")
                if not phrase_notes:
                    continue
                resolved_notes = build_diffsinger_note_sequence(
                    phrase_notes,
                    project,
                    track.language,
                    resources,
                    diffsinger_language=lang_hint,
                )
                segments, origin_ms, resolved_notes = self._build_initial_layout(resolved_notes, resources, frame_ms)
                segments, pred_midi, _dur_ms, _pitch_ms, _hit = self._run_predictors_cached(
                    vb,
                    resources,
                    segments,
                    resolved_notes,
                    origin_ms,
                    frame_ms,
                    steps,
                    speaker_mix,
                )
                total_frames = sum(seg.duration_frames for seg in segments)
                pred_midi = self._apply_note_pitch_modulation(
                    project, track, origin_ms, frame_ms, total_frames, pred_midi, notes_override=phrase_notes
                )
                for idx in range(HEAD_FRAMES, max(HEAD_FRAMES, total_frames - TAIL_FRAMES)):
                    t_s = (origin_ms + idx * frame_ms) / 1000.0
                    if t_s < 0.0:
                        continue
                    m = float(pred_midi[idx])
                    if not math.isfinite(m):
                        continue
                    hz = float(midi_to_hz(m))
                    if not math.isfinite(hz):
                        continue
                    times.append(round(t_s, 5))
                    midi_out.append(round(m, 3))
                    f0_hz.append(round(hz, 3))

                note_start_ms_by_id = {rn.note_id: rn.start_ms for rn in resolved_notes if rn.note_id}
                for seg in segments:
                    if seg.note_index >= 0 and seg.phoneme not in {"SP", "AP"}:
                        note_start = note_start_ms_by_id.get(seg.note_id, seg.start_ms)
                        phoneme_timings.append({
                            "note_id": seg.note_id,
                            "symbol": seg.phoneme,
                            "start_ms": round(seg.start_ms, 2),
                            "relative_start_ms": round(seg.start_ms - note_start, 2),
                            "duration_ms": round(seg.duration_ms, 2),
                            "duration_frames": int(seg.duration_frames),
                            "is_vowel": bool(seg.is_vowel),
                        })
        return {
            "voicebank_id": vb.id,
            "voicebank_name": vb.name,
            "frame_ms": round(frame_ms, 4),
            "times": times,
            "f0_hz": f0_hz,
            "pitch_midi": midi_out,
            "phoneme_timings": phoneme_timings,
        }

    def _split_notes_into_phrases(self, project: Project, notes: list[Any]) -> list[list[Any]]:
        ordered = sorted(notes, key=lambda n: (n.start_ticks, n.pitch, n.id))
        if len(ordered) <= 1:
            return [ordered]
        phrases: list[list[Any]] = []
        current: list[Any] = []
        cur_end_ms = -float("inf")
        for note in ordered:
            is_ext = str(getattr(note, "lyric", "") or "").strip() in {"-", "+"}
            ns_ms = float(project.ticks_to_seconds(note.start_ticks)) * 1000.0
            ne_ms = float(project.ticks_to_seconds(note.end_ticks)) * 1000.0
            if current and not is_ext and (ns_ms - cur_end_ms) >= DIFFSINGER_PHRASE_REST_SPLIT_MS:
                phrases.append(current)
                current = [note]
                cur_end_ms = ne_ms
            else:
                current.append(note)
                cur_end_ms = max(cur_end_ms, ne_ms)
        if current:
            phrases.append(current)
        return phrases

    def _phrase_cache_key(
        self,
        vb: DiffSingerVoicebank,
        vocoder: DiffSingerVocoderInfo,
        segments: list[_PaddedSegment],
        frame_midis: np.ndarray,
        air_vals: np.ndarray,
        tension_vals: np.ndarray,
        energy_vals: np.ndarray,
        falsetto_vals: np.ndarray,
        gender_vals: np.ndarray,
        req_steps: int,
        req_depth: float,
        pitch_shift: int,
        target_sample_rate: int,
        speaker_mix: dict[str, float],
        precision: str,
    ) -> str:
        acoustic_mtime = 0
        variance_mtime = 0
        voc_mtime = 0
        try:
            acoustic_mtime = Path(vb.acoustic_path).stat().st_mtime_ns
        except OSError:
            pass
        if getattr(vb, "variance_path", ""):
            try:
                variance_mtime = Path(vb.variance_path).stat().st_mtime_ns
            except OSError:
                pass
        try:
            voc_mtime = Path(vocoder.model_path).stat().st_mtime_ns
        except OSError:
            pass
        h = hashlib.sha256()
        meta = json.dumps(
            {
                "vb": vb.id,
                "am": acoustic_mtime,
                "varm": variance_mtime,
                "voc": vocoder.id,
                "vm": voc_mtime,
                "steps": int(req_steps),
                "depth": round(float(req_depth), 4),
                "ps": int(pitch_shift),
                "sr": int(target_sample_rate),
                "prec": precision,
                "mix": sorted(speaker_mix.items()),
                "segs": [(s.phoneme, int(s.duration_frames), int(s.lang_id)) for s in segments],
            },
            sort_keys=True,
        )
        h.update(meta.encode())
        for arr in (frame_midis, air_vals, tension_vals, energy_vals, falsetto_vals, gender_vals):
            h.update(np.ascontiguousarray(arr, dtype=np.float32).tobytes())
        return h.hexdigest()[:32]

    @staticmethod
    def _build_phoneme_timings(
        segments: list[_PaddedSegment],
        resolved_notes: list[ResolvedNotePhonemes],
    ) -> list[dict[str, Any]]:
        note_start_ms_by_id = {rn.note_id: rn.start_ms for rn in resolved_notes if rn.note_id}
        return [
            {
                "note_id": seg.note_id,
                "symbol": seg.phoneme,
                "start_ms": round(seg.start_ms, 2),
                "relative_start_ms": round(seg.start_ms - note_start_ms_by_id.get(seg.note_id, seg.start_ms), 2),
                "duration_ms": round(seg.duration_ms, 2),
                "duration_frames": int(seg.duration_frames),
                "is_vowel": bool(seg.is_vowel),
            }
            for seg in segments
            if seg.note_index >= 0 and seg.phoneme not in {"SP", "AP"}
        ]

    def _synthesize_phrase(
        self,
        project: Project,
        track: Track,
        phrase_notes: list[Any],
        vb: DiffSingerVoicebank,
        vocoder: DiffSingerVocoderInfo,
        resources: DsPhonemeResources,
        frame_ms: float,
        speaker_mix: dict[str, float],
        req_steps: int,
        req_depth: float,
        lang_hint: str,
        target_sample_rate: int,
        cancellation: CancellationToken | None,
        progress,
        continuation_seed: dict | None = None,
    ) -> dict[str, Any]:
        ph_t0 = time.perf_counter()
        resolved_notes = build_diffsinger_note_sequence(
            phrase_notes,
            project,
            track.language,
            resources,
            diffsinger_language=lang_hint,
            continuation_seed=continuation_seed,
        )
        segments, origin_ms, resolved_notes = self._build_initial_layout(resolved_notes, resources, frame_ms)
        phoneme_ms = round((time.perf_counter() - ph_t0) * 1000.0, 2)

        pitch_steps = min(req_steps, 12) if vb.has_pitch else req_steps
        segments, pred_midi, dur_ms, pitch_ms, pred_cache_hit = self._run_predictors_cached(
            vb,
            resources,
            segments,
            resolved_notes,
            origin_ms,
            frame_ms,
            pitch_steps,
            speaker_mix,
        )
        total_frames = sum(seg.duration_frames for seg in segments)
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("cancelled during DiffSinger duration prediction")

        frame_midis, unshifted_f0 = self._compose_expression_pitch(
            project,
            track,
            origin_ms,
            frame_ms,
            total_frames,
            pred_midi,
            resolved_notes,
            notes_override=phrase_notes,
        )
        pitch_shift = int(getattr(track, "vocal_pitch_shift", 0) or 0)
        if abs(pitch_shift) > 0:
            shifted_f0 = (unshifted_f0 * (2.0 ** (pitch_shift / 12.0))).astype(np.float32)
        else:
            shifted_f0 = unshifted_f0

        frame_times_s = np.maximum(0.0, (origin_ms + np.arange(total_frames, dtype=np.float64) * frame_ms) / 1000.0)
        eff_auto = track.active_vocal_automation(copy_points=False)
        air_vals = _sample_automation_frames(list(eff_auto.air), project, frame_times_s, 0.5)
        tension_vals = _sample_automation_frames(list(eff_auto.tension), project, frame_times_s, 0.5)
        energy_vals = _sample_automation_frames(list(eff_auto.energy), project, frame_times_s, 0.5)
        falsetto_vals = _sample_automation_frames(list(eff_auto.falsetto), project, frame_times_s, 0.5)
        gender_vals = _sample_automation_frames(list(getattr(eff_auto, "gender", []) or []), project, frame_times_s, 0.5)

        anchor_s = float(project.ticks_to_seconds(min(n.start_ticks for n in phrase_notes)))
        prec = self._resolve_precision()
        phrase_key = self._phrase_cache_key(
            vb,
            vocoder,
            segments,
            frame_midis,
            air_vals,
            tension_vals,
            energy_vals,
            falsetto_vals,
            gender_vals,
            req_steps,
            req_depth,
            pitch_shift,
            int(target_sample_rate),
            speaker_mix,
            prec,
        )
        with self._lock:
            cached_phrase = self._phrase_cache.get(phrase_key)
            if cached_phrase is not None:
                self._phrase_cache.move_to_end(phrase_key)
                self._phrase_cache_hits += 1
                self._touch_cached_sessions([vb.acoustic_path, vocoder.model_path])
                abs_pred_times = [anchor_s + dt for dt in cached_phrase["rel_pred_times"]]
                return {
                    **cached_phrase,
                    "body": cached_phrase["body"].copy(),
                    "body_start_s": anchor_s + float(cached_phrase["rel_body_start_s"]),
                    "pred_times_out": abs_pred_times,
                    "phoneme_timings": self._build_phoneme_timings(segments, resolved_notes),
                    "has_voiced": any(not rn.is_rest for rn in resolved_notes),
                    "timings_ms": {
                        "phoneme_ms": phoneme_ms,
                        "dur_ms": dur_ms,
                        "pitch_ms": pitch_ms,
                        "variance_ms": 0.0,
                        "acoustic_ms": 0.0,
                        "vocoder_ms": 0.0,
                        "resample_ms": 0.0,
                    },
                    "pred_cache_hit": pred_cache_hit,
                    "phrase_cache_hit": True,
                }

        if progress:
            progress(0.46, "predicting DiffSinger neural variance curves")
        var_t0 = time.perf_counter()
        var_midis = (
            np.clip(frame_midis + float(pitch_shift), 24.0, 108.0).astype(np.float32)
            if abs(pitch_shift) > 0
            else frame_midis
        )
        var_preds = self._predict_variance(
            vb, resources, segments, var_midis, total_frames, pitch_steps, speaker_mix
        )
        variance_ms = round((time.perf_counter() - var_t0) * 1000.0, 2)

        acoustic_sess = self._get_session(vb.acoustic_path)
        a_names = _session_input_names(acoustic_sess)
        hidden = int(vb.raw_config.get("hidden_size", 384) or 384)
        tokens = np.array([[int(resources.phoneme_to_id.get(seg.phoneme, resources.phoneme_to_id.get("SP", 0))) for seg in segments]], dtype=np.int64)
        durations = np.array([[int(seg.duration_frames) for seg in segments]], dtype=np.int64)
        f0_for_acoustic = shifted_f0

        acoustic_inputs: dict[str, Any] = {
            "tokens": tokens,
            "durations": durations,
            "f0": f0_for_acoustic.reshape(1, total_frames).astype(np.float32),
        }
        if "languages" in a_names:
            acoustic_inputs["languages"] = np.array([[int(seg.lang_id) for seg in segments]], dtype=np.int64)
        if "spk_embed" in a_names:
            vec = self._speaker_vector(vb, "acoustic", speaker_mix, hidden)
            acoustic_inputs["spk_embed"] = np.broadcast_to(vec, (1, total_frames, hidden)).copy()
        neural_channels: list[str] = []
        if "gender" in a_names:
            raw_shift_range = (
                (vb.raw_config.get("augmentation_args") or {})
                .get("random_pitch_shifting", {})
                .get("range")
                or [-12.0, 12.0]
            )
            r_min = float(raw_shift_range[0]) if len(raw_shift_range) >= 1 else -12.0
            r_max = float(raw_shift_range[1]) if len(raw_shift_range) >= 2 else 12.0
            pos_scale = 0.0 if abs(r_max) < 1e-6 else (12.0 / r_max / 100.0)
            neg_scale = 0.0 if abs(r_min) < 1e-6 else (-12.0 / r_min / 100.0)
            genc = (gender_vals - 0.5) * 200.0
            # OpenUtau GENC convention: positive GENC shifts formants down (deeper voice),
            # negative GENC shifts formants up (brighter/higher formant).
            gender_tensor = np.where(genc < 0.0, -genc * pos_scale, -genc * neg_scale)
            acoustic_inputs["gender"] = np.clip(gender_tensor, -1.0, 1.0).reshape(1, total_frames).astype(np.float32)
            neural_channels.append("gender")
        if "velocity" in a_names:
            acoustic_inputs["velocity"] = np.ones((1, total_frames), dtype=np.float32)

        def _fallback_dbfs_curve(active_db: float, ap_db: float, unvoiced_db: float | None = None) -> np.ndarray:
            arr = np.full(total_frames, -96.0, dtype=np.float32)
            pos = 0
            for seg in segments:
                n_fr = max(0, int(seg.duration_frames))
                end_pos = min(total_frames, pos + n_fr)
                if end_pos > pos:
                    if seg.phoneme == "AP":
                        arr[pos:end_pos] = ap_db
                    elif not seg.is_rest and seg.phoneme != "SP":
                        if unvoiced_db is not None and not seg.is_vowel and not seg.is_glide:
                            arr[pos:end_pos] = unvoiced_db
                        else:
                            arr[pos:end_pos] = active_db
                pos = end_pos
            return arr

        if "breathiness" in a_names:
            base_b = var_preds.get("breathiness")
            if base_b is None or len(base_b) != total_frames or not np.isfinite(base_b).all():
                base_b = _fallback_dbfs_curve(active_db=-36.0, ap_db=-24.0)
            # OpenUtau BREC math + falsetto breathiness synergy
            brec_user = (air_vals - 0.5) * 200.0 + np.maximum(0.0, falsetto_vals - 0.5) * 80.0
            acoustic_inputs["breathiness"] = np.clip(base_b + brec_user * 12.0 / 100.0, -96.0, 0.0).reshape(1, total_frames).astype(np.float32)
            neural_channels.append("air")
        if "tension" in a_names:
            base_t = var_preds.get("tension", np.zeros(total_frames, dtype=np.float32))
            if len(base_t) != total_frames or not np.isfinite(base_t).all():
                base_t = np.zeros(total_frames, dtype=np.float32)
            tenc_user = (tension_vals - 0.5) * 200.0
            acoustic_inputs["tension"] = np.clip(base_t + tenc_user / 20.0, -10.0, 10.0).reshape(1, total_frames).astype(np.float32)
            neural_channels.append("tension")
        if "energy" in a_names:
            base_e = var_preds.get("energy")
            if base_e is None or len(base_e) != total_frames or not np.isfinite(base_e).all():
                base_e = _fallback_dbfs_curve(active_db=-18.0, ap_db=-36.0)
            ene_user = (energy_vals - 0.5) * 200.0
            acoustic_inputs["energy"] = np.clip(base_e + ene_user * 12.0 / 100.0, -96.0, 0.0).reshape(1, total_frames).astype(np.float32)
            neural_channels.append("energy")
        if "voicing" in a_names:
            base_v = var_preds.get("voicing")
            if base_v is None or len(base_v) != total_frames or not np.isfinite(base_v).all():
                base_v = _fallback_dbfs_curve(active_db=-18.0, ap_db=-96.0, unvoiced_db=-60.0)
            voic_user = 100.0 - np.maximum(0.0, falsetto_vals - 0.5) * 200.0
            acoustic_inputs["voicing"] = np.clip(base_v + (voic_user - 100.0) * 12.0 / 100.0, -96.0, 0.0).reshape(1, total_frames).astype(np.float32)
            neural_channels.append("falsetto")

        continuous = bool(vb.variance_capabilities.get("use_continuous_acceleration", False))
        if continuous:
            if "steps" in a_names:
                acoustic_inputs["steps"] = _pack_scalar_or_1d(acoustic_sess, "steps", max(1, req_steps), np.int64)
            if "depth" in a_names:
                acoustic_inputs["depth"] = _pack_scalar_or_1d(acoustic_sess, "depth", req_depth, np.float32)
        else:
            speedup, depth_int = _discrete_speedup_and_depth(
                req_steps,
                req_depth,
                use_variable_depth=bool(vb.variance_capabilities.get("use_variable_depth", False)),
            )
            if "speedup" in a_names:
                acoustic_inputs["speedup"] = _pack_scalar_or_1d(acoustic_sess, "speedup", speedup, np.int64)
            if depth_int is not None and "depth" in a_names:
                acoustic_inputs["depth"] = _pack_scalar_or_1d(acoustic_sess, "depth", depth_int, np.int64)

        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("cancelled before DiffSinger acoustic inference")
        if progress:
            progress(0.65, f"synthesizing acoustic mel ({req_steps} steps)")
        voc_sess = self._get_session(vocoder.model_path, precision_override="fp32")
        a_base = vb.mel_spec.mel_base
        v_base = vocoder.mel_spec.mel_base
        f0_voc_input = f0_for_acoustic.reshape(1, total_frames).astype(np.float32)

        ac_t0 = time.perf_counter()
        waveform: np.ndarray | None = None
        vocoder_ms = 0.0
        if v_base == a_base and prec == "fp32" and self._can_gpu_chain(acoustic_sess, voc_sess):
            try:
                ac_gpu_out = self._run_ort_session_cuda_outputs(acoustic_sess, acoustic_inputs)
                acoustic_ms = round((time.perf_counter() - ac_t0) * 1000.0, 2)
                if cancellation is not None and cancellation.cancelled:
                    raise JobCancelled("cancelled before DiffSinger vocoder")
                if progress:
                    progress(0.84, f"vocoding waveform ({vocoder.name})")
                voc_t0 = time.perf_counter()
                mel_gpu = ac_gpu_out.get("mel") or next(iter(ac_gpu_out.values()))
                waveform = np.asarray(
                    self._run_ort_session_with_ortvalues(voc_sess, {"mel": mel_gpu, "f0": f0_voc_input})[0],
                    dtype=np.float32,
                ).reshape(-1)
                if not np.isfinite(waveform).all():
                    waveform = None
                vocoder_ms = round((time.perf_counter() - voc_t0) * 1000.0, 2)
            except JobCancelled:
                raise
            except Exception:
                waveform = None

        if waveform is None:
            ac_t0 = time.perf_counter()
            mel = np.asarray(
                self._run_ort_session(acoustic_sess, acoustic_inputs, model_path=vb.acoustic_path)[0],
                dtype=np.float32,
            )
            if prec != "fp32" and not np.isfinite(mel).all():
                logger.warning("DiffSinger %s acoustic output contained non-finite values; retrying FP32", prec)
                self._last_precision_fallback = "fp32"
                resolved_ac = str(Path(vb.acoustic_path).expanduser().resolve())
                with self._lock:
                    self._fp32_fallback_models.add(resolved_ac)
                    stale_keys = [
                        k for k in self._sessions
                        if k.startswith(f"{resolved_ac}::") and "::fp32::" not in k
                    ]
                    for k in stale_keys:
                        self._sessions.pop(k, None)
                fp32_sess = self._get_session(vb.acoustic_path, precision_override="fp32")
                mel = np.asarray(
                    self._run_ort_session(fp32_sess, acoustic_inputs, model_path=vb.acoustic_path)[0],
                    dtype=np.float32,
                )
            if not np.isfinite(mel).all():
                raise EngineUnavailable("DiffSinger acoustic model produced non-finite mel values")
            acoustic_ms = round((time.perf_counter() - ac_t0) * 1000.0, 2)

            # Convert mel logarithmic base cleanly when acoustic & vocoder differ
            if v_base != a_base:
                if v_base == "e" and a_base == "10":
                    mel = mel * _LN10
                elif v_base == "10" and a_base == "e":
                    mel = mel * _LOG10E

            if cancellation is not None and cancellation.cancelled:
                raise JobCancelled("cancelled before DiffSinger vocoder")
            if progress:
                progress(0.84, f"vocoding waveform ({vocoder.name})")
            voc_t0 = time.perf_counter()
            waveform = np.asarray(
                self._run_ort_session(
                    voc_sess,
                    {"mel": mel, "f0": f0_voc_input},
                    model_path=vocoder.model_path,
                )[0],
                dtype=np.float32,
            ).reshape(-1)
            if not np.isfinite(waveform).all():
                raise EngineUnavailable("DiffSinger vocoder produced non-finite waveform samples")
            vocoder_ms = round((time.perf_counter() - voc_t0) * 1000.0, 2)

        src_sr = int(vocoder.mel_spec.sample_rate)
        hop = int(vb.mel_spec.hop_size)
        head_samples = HEAD_FRAMES * hop
        tail_samples = TAIL_FRAMES * hop
        body = waveform[head_samples:max(head_samples, len(waveform) - tail_samples)]
        body_start_s = (origin_ms + HEAD_FRAMES * frame_ms) / 1000.0

        res_t0 = time.perf_counter()
        if int(target_sample_rate) != src_sr and len(body) > 0:
            gcd = math.gcd(int(target_sample_rate), src_sr)
            body = scipy_signal.resample_poly(body, int(target_sample_rate) // gcd, src_sr // gcd).astype(np.float32)
            out_sr = int(target_sample_rate)
        else:
            out_sr = src_sr
        if len(body) > 4:
            edge_fade = min(len(body) // 4, max(1, int(round(0.006 * out_sr))))
            if edge_fade > 1:
                body = np.array(body, dtype=np.float32, copy=True)
                body[:edge_fade] *= np.linspace(0.0, 1.0, edge_fade, dtype=np.float32)
                body[-edge_fade:] *= np.linspace(1.0, 0.0, edge_fade, dtype=np.float32)
        resample_ms = round((time.perf_counter() - res_t0) * 1000.0, 2)

        pred_times_out: list[float] = []
        pred_f0_out: list[float] = []
        pred_midi_out: list[float] = []
        for idx in range(HEAD_FRAMES, max(HEAD_FRAMES, total_frames - TAIL_FRAMES)):
            ts = (origin_ms + idx * frame_ms) / 1000.0
            if ts >= 0.0:
                m = float(pred_midi[idx])
                if not math.isfinite(m):
                    continue
                hz = float(midi_to_hz(m))
                if not math.isfinite(hz):
                    continue
                pred_times_out.append(ts)
                pred_midi_out.append(m)
                pred_f0_out.append(hz)

        phoneme_timings = self._build_phoneme_timings(segments, resolved_notes)
        cache_entry = {
            "body": body.copy(),
            "rel_body_start_s": body_start_s - anchor_s,
            "out_sr": out_sr,
            "rel_pred_times": [ts - anchor_s for ts in pred_times_out],
            "pred_f0_out": list(pred_f0_out),
            "pred_midi_out": list(pred_midi_out),
            "phoneme_timings": phoneme_timings,
            "neural_channels": list(neural_channels),
            "has_voiced": any(not rn.is_rest for rn in resolved_notes),
        }
        with self._lock:
            self._phrase_cache[phrase_key] = cache_entry
            self._phrase_cache.move_to_end(phrase_key)
            while len(self._phrase_cache) > _MAX_PHRASE_CACHE:
                self._phrase_cache.popitem(last=False)

        return {
            **cache_entry,
            "body": body,
            "body_start_s": body_start_s,
            "pred_times_out": pred_times_out,
            "timings_ms": {
                "phoneme_ms": phoneme_ms,
                "dur_ms": dur_ms,
                "pitch_ms": pitch_ms,
                "variance_ms": variance_ms,
                "acoustic_ms": acoustic_ms,
                "vocoder_ms": vocoder_ms,
                "resample_ms": resample_ms,
            },
            "pred_cache_hit": pred_cache_hit,
            "phrase_cache_hit": False,
        }

    def synthesize(
        self,
        project: Project,
        track: Track,
        output_path: Path,
        *,
        voicebank_id: str = "",
        vocoder_id: str = "",
        target_sample_rate: int = 44100,
        steps: int | None = None,
        depth: float | None = None,
        cancellation: CancellationToken | None = None,
        progress=None,
        continuation_seed: dict | None = None,
    ) -> DiffSingerSynthesisResult:
        """Synthesize full vocal track via OpenUtau DiffSinger ONNX models & write WAV."""
        total_t0 = time.perf_counter()
        notes = track.active_vocal_notes()
        if not notes:
            raise ValueError("Track has no active vocal notes to synthesize")
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("cancelled before DiffSinger synthesis")
        if self._uses_worker_proxy():
            with self._acquire_vram(cancellation=cancellation, force_gpu=True):
                raw = self._get_worker().synthesize(
                    project,
                    track,
                    output_path,
                    voicebank_id=voicebank_id,
                    vocoder_id=vocoder_id,
                    target_sample_rate=target_sample_rate,
                    steps=steps,
                    depth=depth,
                    cancellation=cancellation,
                    progress=progress,
                    continuation_seed=continuation_seed,
                )
            return DiffSingerSynthesisResult(
                audio=raw["audio"],
                sample_rate=int(raw["sample_rate"]),
                predicted_times=raw["predicted_times"],
                predicted_f0_hz=raw["predicted_f0_hz"],
                predicted_midi=raw["predicted_midi"],
                phoneme_timings=list(raw.get("phoneme_timings") or []),
                expression_mode=str(raw.get("expression_mode") or "post_render_dsp"),
                neural_channels=list(raw.get("neural_channels") or []),
                voicebank_id=str(raw.get("voicebank_id") or ""),
                vocoder_id=str(raw.get("vocoder_id") or ""),
                stage_timings_ms=dict(raw.get("stage_timings_ms") or {}),
            )

        lang_hint = getattr(track, "diffsinger_language", "") or track.language
        vb = self.library.select_voicebank(
            voicebank_id=voicebank_id or getattr(track, "diffsinger_voicebank_id", ""),
            language=lang_hint,
        )
        vocoder: DiffSingerVocoderInfo = self.library.resolve_vocoder_for_voicebank(
            vb,
            vocoder_id=vocoder_id or getattr(track, "diffsinger_vocoder_id", ""),
        )
        resources = load_voicebank_phoneme_resources(vb)
        frame_ms = 1000.0 * float(vb.mel_spec.hop_size) / float(vb.mel_spec.sample_rate)
        raw_mix = dict(getattr(track, "diffsinger_speaker_mix", {}) or {})
        speaker_mix = validate_speaker_mix(vb, raw_mix) if raw_mix else {}
        raw_steps = steps if steps is not None else getattr(track, "diffsinger_steps", 20)
        if isinstance(raw_steps, bool):
            raise ValueError("diffsinger_steps must be an integer between 1 and 200")
        if raw_steps is None or (steps is None and raw_steps == 0):
            raw_steps = 20
        if isinstance(raw_steps, float) and (not math.isfinite(raw_steps) or not raw_steps.is_integer()):
            raise ValueError("diffsinger_steps must be an integer between 1 and 200")
        req_steps = int(raw_steps)
        if not 1 <= req_steps <= 200:
            raise ValueError("diffsinger_steps must be between 1 and 200")
        req_depth = float(depth if depth is not None else getattr(track, "diffsinger_depth", 1.0) if getattr(track, "diffsinger_depth", None) is not None else 1.0)
        if not math.isfinite(req_depth) or req_depth <= 0.0:
            raise ValueError("diffsinger_depth must be finite and positive")
        if vb.variance_capabilities.get("use_variable_depth"):
            max_d = float(vb.variance_capabilities.get("max_depth", 1.0) or 1.0)
            req_depth = min(max(0.01, req_depth), max(0.01, max_d))

        if progress:
            progress(0.10, f"resolving DiffSinger phonemes ({vb.name})")
        phrases = self._split_notes_into_phrases(project, notes)
        end_s = max(float(project.ticks_to_seconds(n.end_ticks)) for n in notes)

        out_sr = int(target_sample_rate)
        timeline = np.zeros(max(1, int(math.ceil((end_s + 0.08) * out_sr))), dtype=np.float32)
        pred_times_out: list[float] = []
        pred_f0_out: list[float] = []
        pred_midi_out: list[float] = []
        phoneme_timings: list[dict[str, Any]] = []
        neural_channels: list[str] = []
        stage_totals: dict[str, float] = {
            "phoneme_ms": 0.0,
            "dur_ms": 0.0,
            "pitch_ms": 0.0,
            "variance_ms": 0.0,
            "acoustic_ms": 0.0,
            "vocoder_ms": 0.0,
            "resample_ms": 0.0,
        }
        pred_cache_hits = 0
        phrase_cache_hits = 0
        voiced_phrase_count = 0

        with self._acquire_vram(cancellation=cancellation):
            for idx, phrase_notes in enumerate(phrases):
                if cancellation is not None and cancellation.cancelled:
                    raise JobCancelled("cancelled during DiffSinger phrase synthesis")
                base_p = 0.10 + 0.78 * (idx / max(1, len(phrases)))
                span_p = 0.78 / max(1, len(phrases))

                def _phrase_progress(p: float, msg: str, *, bp: float = base_p, sp: float = span_p) -> None:
                    if progress:
                        progress(bp + max(0.0, min(1.0, p)) * sp, msg)

                res = self._synthesize_phrase(
                    project,
                    track,
                    phrase_notes,
                    vb,
                    vocoder,
                    resources,
                    frame_ms,
                    speaker_mix,
                    req_steps,
                    req_depth,
                    lang_hint,
                    target_sample_rate,
                    cancellation,
                    _phrase_progress if len(phrases) > 1 else progress,
                    continuation_seed=continuation_seed if idx == 0 else None,
                )
                if res.get("has_voiced", True):
                    voiced_phrase_count += 1
                out_sr = int(res["out_sr"])
                body = np.asarray(res["body"], dtype=np.float32)
                body_start_s = float(res["body_start_s"])
                if len(phrases) > 1 and len(body) > 8:
                    fade = min(int(round(0.012 * out_sr)), len(body) // 6)
                    if fade > 1:
                        ramp = (0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, fade, dtype=np.float32)))
                        body = body.copy()
                        body[:fade] *= ramp
                        body[-fade:] *= ramp[::-1]

                start_sample = int(round(body_start_s * out_sr))
                if start_sample < 0:
                    trim = min(len(body), -start_sample)
                    body = body[trim:]
                    start_sample = 0
                if start_sample + len(body) > len(timeline):
                    timeline = np.pad(timeline, (0, start_sample + len(body) - len(timeline)))
                timeline[start_sample:start_sample + len(body)] += body

                pred_times_out.extend(res["pred_times_out"])
                pred_f0_out.extend(res["pred_f0_out"])
                pred_midi_out.extend(res["pred_midi_out"])
                phoneme_timings.extend(res["phoneme_timings"])
                for chan in res["neural_channels"]:
                    if chan not in neural_channels:
                        neural_channels.append(chan)
                for key, val in (res.get("timings_ms") or {}).items():
                    stage_totals[key] = round(stage_totals.get(key, 0.0) + float(val), 2)
                if res.get("pred_cache_hit"):
                    pred_cache_hits += 1
                if res.get("phrase_cache_hit"):
                    phrase_cache_hits += 1

        if len(timeline) and not np.isfinite(timeline).all():
            raise EngineUnavailable("DiffSinger produced non-finite audio samples")
        timeline = timeline.astype(np.float32, copy=False)
        peak = float(np.max(np.abs(timeline))) if len(timeline) else 0.0
        if len(phrases) > 0 and voiced_phrase_count > 0 and len(timeline) > 0 and peak <= 1e-5:
            raise EngineUnavailable("DiffSinger produced silent output")
        if peak > 0.98:
            timeline *= 0.98 / peak

        import soundfile as sf
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_wav = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.wav")
        try:
            sf.write(str(tmp_wav), timeline, out_sr, subtype="PCM_24")
            atomic_replace(tmp_wav, target)
        finally:
            tmp_wav.unlink(missing_ok=True)

        if len(neural_channels) >= 4:
            expr_mode = "neural_variance"
        elif neural_channels:
            expr_mode = "hybrid_neural_dsp"
        else:
            expr_mode = "post_render_dsp"

        stage_totals["total_ms"] = round((time.perf_counter() - total_t0) * 1000.0, 2)
        stage_totals["phrase_count"] = float(len(phrases))
        stage_totals["predictor_cache_hit"] = 1.0 if pred_cache_hits else 0.0
        stage_totals["phrase_cache_hits"] = float(phrase_cache_hits)

        with self._lock:
            self._renders_completed += 1

        return DiffSingerSynthesisResult(
            audio=timeline,
            sample_rate=out_sr,
            predicted_times=np.asarray(pred_times_out, dtype=np.float32),
            predicted_f0_hz=np.asarray(pred_f0_out, dtype=np.float32),
            predicted_midi=np.asarray(pred_midi_out, dtype=np.float32),
            phoneme_timings=phoneme_timings,
            expression_mode=expr_mode,
            neural_channels=neural_channels,
            voicebank_id=vb.id,
            vocoder_id=vocoder.id,
            stage_timings_ms=stage_totals,
        )
