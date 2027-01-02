from __future__ import annotations

import inspect
import json
import logging
import math
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from bdf_studio.core.audio import check_audio_file_budget, read_audio, resample_audio
from bdf_studio.core.gpu_detection import apply_rocm_subprocess_env, is_torch_rocm_runtime
from bdf_studio.core.platform_utils import (
    atomic_copy_file,
    atomic_replace,
    env_get,
    strip_windows_verbatim_prefix,
)

from .acestep_worker import (
    ACESTEP_WORKER_BACKEND_ENV,
    AceStepWorkerManager,
    AceStepWorkerProtocolError,
    _probe_cuda_sm_major,
    resolve_acestep_precision,
)
from .base import EngineUnavailable
from .downloader import external_dir
from .processes import CancellationToken, run_cancellable
from .vram import VRAMManager, vram_manager

_DEFAULT_RUN_CANCELLABLE = run_cancellable

logger = logging.getLogger(__name__)

ACESTEP_TRACK_NAMES = (
    "woodwinds", "brass", "fx", "synth", "strings", "percussion",
    "keyboard", "guitar", "bass", "drums", "backing_vocals", "vocals",
)
DEFAULT_COMPLETE_TRACK_CLASSES = ("drums", "bass", "keyboard", "guitar")
ACESTEP_INSTRUMENT_TRACK_NAMES = tuple(name for name in ACESTEP_TRACK_NAMES if name not in {"vocals", "backing_vocals"})
# ACE-Step 1.5 documents text2music durations as 10-600 seconds. Shorter
# silence-conditioned inputs can collapse the turbo DiT/VAE chain into DC-like output.
TEXT2MUSIC_MINIMUM_GENERATION_SECONDS = 10.0
# ACE-Step documents 8-step generation for turbo models and 32-100 steps for
# non-distilled base models. complete/lego/extract are forced onto the base model upstream.
BASE_MODEL_TASK_TYPES = {"complete", "lego", "extract"}
TURBO_INFERENCE_STEPS = 8
BASE_MODEL_INFERENCE_STEPS = 32
LEGO_INFERENCE_STEPS = 50
# Physical Tesla T4 (SM 7.5, FP32) validation measured a 10366 MiB CUDA process peak
# for a full-length complete/vocal2bgm generation. Preserve this 10.5 GB gate on
# pre-Ampere GPUs and explicit FP32 runs. On Ampere+ (SM >= 8.0) BF16 GPUs, RTX 4070
# Super (12 GB) profiling measured +4.9 GiB delta (full offload), +6.36 GiB delta
# (hybrid offload), and +7.74 GiB delta (full GPU residency / 8.88 GiB total peak).
ACESTEP_CUDA_ESTIMATED_GB = 10.5
ACESTEP_OFFLOAD_ENV = "BDF_STUDIO_ACESTEP_OFFLOAD"
ACESTEP_AMPERE_BF16_FULL_OFFLOAD_GB = 5.8
ACESTEP_AMPERE_BF16_HYBRID_OFFLOAD_GB = 7.2
ACESTEP_AMPERE_BF16_NO_OFFLOAD_GB = 8.6
ACESTEP_AUTO_NO_OFFLOAD_FREE_GB = 8.8
ACESTEP_AUTO_HYBRID_FREE_GB = 7.2


def _normalize_offload_setting(raw_offload: str | None) -> str:
    raw = str(
        raw_offload if raw_offload is not None else env_get(ACESTEP_OFFLOAD_ENV, "auto") or "auto"
    ).strip().lower()
    if raw in {"none", "off", "false", "0", "gpu", "resident"}:
        return "none"
    if raw in {"hybrid", "dit", "keep_dit"}:
        return "hybrid"
    if raw in {"full", "cpu", "all", "true", "1"}:
        return "full"
    return "auto"


def resolve_acestep_estimated_vram_gb(
    device: str,
    *,
    raw_offload: str | None = None,
    precision: str | None = None,
    is_cuda_available: bool | None = None,
    sm_major: int | None = None,
) -> tuple[float, float | None]:
    """Return ``(minimum_gb, preferred_gb)`` VRAM reservation for ACE-Step 1.5.

    Pre-Ampere GPUs, CPU-only environments, and explicit FP32 runs keep the full
    10.5 GB reservation measured on Tesla T4. Ampere+ (SM >= 8.0) BF16 runs reserve
    the actual offload-tier footprint while requesting ``preferred_gb`` headroom so
    cooperating external services (such as ACE Music Flash) can auto-release VRAM.
    """
    if device == "cpu":
        return ACESTEP_CUDA_ESTIMATED_GB, None
    if is_cuda_available is None or sm_major is None:
        probed_ok, probed_major = _probe_cuda_sm_major(device)
        if is_cuda_available is None:
            is_cuda_available = probed_ok
        if sm_major is None:
            sm_major = probed_major
    _forced_dtype, precision_label = resolve_acestep_precision(
        device,
        precision,
        is_cuda_available=is_cuda_available,
        sm_major=sm_major,
    )
    if not is_cuda_available or sm_major is None or sm_major < 8 or precision_label == "fp32":
        return ACESTEP_CUDA_ESTIMATED_GB, None
    setting = _normalize_offload_setting(raw_offload)
    if setting == "none":
        return ACESTEP_AMPERE_BF16_NO_OFFLOAD_GB, None
    if setting == "hybrid":
        return ACESTEP_AMPERE_BF16_HYBRID_OFFLOAD_GB, None
    if setting == "full":
        return ACESTEP_AMPERE_BF16_FULL_OFFLOAD_GB, None
    return ACESTEP_AMPERE_BF16_FULL_OFFLOAD_GB, ACESTEP_AUTO_NO_OFFLOAD_FREE_GB


def resolve_acestep_offload_mode(
    device: str,
    *,
    available_gb: float | None = None,
    raw_offload: str | None = None,
    precision: str | None = None,
    is_cuda_available: bool | None = None,
    sm_major: int | None = None,
    sticky_mode: str | None = None,
) -> tuple[str, bool, bool]:
    """Resolve ``(mode, offload_to_cpu, offload_dit_to_cpu)`` safely for the current GPU."""
    setting = _normalize_offload_setting(raw_offload)
    if setting == "none":
        return "none", False, False
    if setting == "hybrid":
        return "hybrid", True, False
    if setting == "full":
        return "full", True, True
    if device == "cpu":
        return "full", True, True
    if is_cuda_available is None or sm_major is None:
        probed_ok, probed_major = _probe_cuda_sm_major(device)
        if is_cuda_available is None:
            is_cuda_available = probed_ok
        if sm_major is None:
            sm_major = probed_major
    _forced_dtype, precision_label = resolve_acestep_precision(
        device,
        precision,
        is_cuda_available=is_cuda_available,
        sm_major=sm_major,
    )
    if not is_cuda_available or sm_major is None or sm_major < 8 or precision_label == "fp32":
        return "full", True, True
    if sticky_mode in {"none", "hybrid", "full"}:
        return (
            sticky_mode,
            sticky_mode != "none",
            sticky_mode == "full",
        )
    if available_gb is None:
        return "full", True, True
    if float(available_gb) >= ACESTEP_AUTO_NO_OFFLOAD_FREE_GB:
        return "none", False, False
    if float(available_gb) >= ACESTEP_AUTO_HYBRID_FREE_GB:
        return "hybrid", True, False
    return "full", True, True


def default_inference_steps_for_task(task_type: str) -> int:
    """Return the upstream-recommended diffusion step count for an ACE-Step task."""
    if task_type == "lego":
        return LEGO_INFERENCE_STEPS
    return BASE_MODEL_INFERENCE_STEPS if task_type in BASE_MODEL_TASK_TYPES else TURBO_INFERENCE_STEPS


def default_shift_for_task(task_type: str) -> float:
    """Return the timestep shift matching the model upstream auto-selects for a task."""
    return 1.0 if task_type in BASE_MODEL_TASK_TYPES else 3.0


def default_guidance_scale_for_task(task_type: str) -> float:
    """Return CFG guidance strength matching non-distilled Base vs. distilled Turbo models."""
    return 7.0 if task_type in BASE_MODEL_TASK_TYPES else 1.0


def default_dcw_enabled_for_task(task_type: str) -> bool:
    """Disable DCW on non-distilled Base tasks to avoid wavelet/noise distortion (upstream #1259/#1266)."""
    return task_type not in BASE_MODEL_TASK_TYPES


def safe_text2music_generation_duration(duration: float) -> float:
    """Return the upstream-safe generation length for a requested musical duration."""
    value = float(duration)
    if not np.isfinite(value) or value <= 0:
        raise ValueError("text-to-music duration must be positive")
    return max(value, TEXT2MUSIC_MINIMUM_GENERATION_SECONDS)


def normalize_complete_track_classes(track_classes: list[str] | tuple[str, ...] | str | None) -> list[str]:
    """Validate and normalize ACE-Step complete accompaniment track classes."""
    if track_classes is None:
        return list(DEFAULT_COMPLETE_TRACK_CLASSES)
    raw = track_classes.split(",") if isinstance(track_classes, str) else list(track_classes)
    normalized: list[str] = []
    invalid: list[str] = []
    for item in raw:
        name = str(item).strip().lower()
        if not name:
            continue
        if name not in ACESTEP_TRACK_NAMES:
            invalid.append(name)
        elif name not in normalized:
            normalized.append(name)
    if invalid:
        raise ValueError("unsupported ACE-Step accompaniment track(s): " + ", ".join(invalid) + "; supported: " + ", ".join(ACESTEP_TRACK_NAMES))
    if not normalized:
        raise ValueError("choose at least one ACE-Step accompaniment track")
    return normalized


def normalize_instrument_track_name(track_name: str | None) -> str:
    """Validate one upstream ACE-Step lego layer track name, including vocal layers."""
    name = str(track_name or "").strip().lower()
    if name not in ACESTEP_TRACK_NAMES:
        raise ValueError("unsupported ACE-Step instrument layer track: " + (name or "<empty>") + "; supported: " + ", ".join(ACESTEP_TRACK_NAMES))
    return name


def normalize_custom_instrument_text(value: str | None) -> str:
    """Validate bounded human-readable custom layer instrumentation text."""
    raw = str(value or "")
    if any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in raw):
        raise ValueError("custom instrument text must not contain control characters")
    text = " ".join(raw.split())
    if not text:
        raise ValueError("custom layer type requires a non-empty custom instrument")
    if len(text) > 120:
        raise ValueError("custom instrument text must be at most 120 characters")
    return text


def normalize_extract_track_name(track_name: str | None) -> str:
    """Validate one upstream ACE-Step extraction stem name, including vocal stems."""
    name = str(track_name or "").strip().lower()
    if name not in ACESTEP_TRACK_NAMES:
        raise ValueError("unsupported ACE-Step extraction track: " + (name or "<empty>") + "; supported: " + ", ".join(ACESTEP_TRACK_NAMES))
    return name


def acestep_repo_path() -> Path:
    return Path(env_get("BDF_STUDIO_ACESTEP_REPO", external_dir() / "ACE-Step-1.5")).resolve()


def _target_duration_seconds(config: dict[str, Any]) -> float | None:
    """Return the production duration implied by an ACE task config."""
    duration = config.get("duration")
    if duration is not None:
        try:
            value = float(duration)
            return value if value > 0 else None
        except (TypeError, ValueError):
            pass
    src_audio = config.get("src_audio")
    if src_audio:
        try:
            info = sf.info(str(src_audio))
            return float(info.frames) / float(info.samplerate)
        except Exception:
            try:
                audio, sr = read_audio(Path(src_audio))
                return float(audio.shape[0]) / float(sr) if sr > 0 else None
            except Exception:
                return None
    return None


def _atomic_write_wav(path: Path, data: np.ndarray, sample_rate: int, *, subtype: str = "PCM_24") -> None:
    tmp_path = path.with_name(f".{path.stem}.{uuid.uuid4().hex}.tmp{path.suffix or '.wav'}")
    try:
        sf.write(str(tmp_path), data, sample_rate, subtype=subtype)
        atomic_replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def fit_audio_duration(path: Path, target_seconds: float | None) -> None:
    """Trim or zero-pad generated audio to the requested production duration."""
    if target_seconds is None:
        return
    target_val = float(target_seconds)
    if not math.isfinite(target_val) or target_val <= 0:
        return
    audio, sample_rate = sf.read(str(path), always_2d=True)
    target_frames = int(round(target_val * sample_rate))
    if target_frames <= 0 or audio.shape[0] == target_frames:
        return
    if audio.shape[0] > target_frames:
        audio = np.array(audio[:target_frames], copy=True)
        fade_frames = min(target_frames, max(1, int(round(0.01 * sample_rate))))
        if fade_frames > 1:
            audio[-fade_frames:] *= np.linspace(1.0, 0.0, fade_frames, dtype=audio.dtype)[:, None]
    else:
        audio = np.pad(audio, ((0, target_frames - audio.shape[0]), (0, 0)), mode="constant")
    _atomic_write_wav(path, audio, sample_rate, subtype="PCM_24")


REPAINT_BOUNDARY_CROSSFADE_SECONDS = 0.08


def _repaint_source_channels(source: np.ndarray, channels: int) -> np.ndarray:
    if source.shape[1] == channels:
        return source
    if source.shape[1] == 1:
        return np.repeat(source, channels, axis=1)
    if channels == 1:
        return source.mean(axis=1, keepdims=True)
    return source[:, :channels]


def _read_audio_with_fallback(path: Path) -> tuple[np.ndarray, int]:
    """Read an audio file via libsndfile with FFmpeg fallback for compressed containers like M4A/AAC."""
    check_audio_file_budget(path)
    try:
        return sf.read(str(path), always_2d=True)
    except Exception:
        audio, sr = read_audio(path)
        arr = np.asarray(audio, dtype=np.float64)
        if arr.ndim == 1:
            arr = arr[:, None]
        return arr, int(sr)


def composite_repaint_output(
    output_path: Path,
    source_audio: Path,
    start_s: float,
    end_s: float,
    fade_seconds: float = REPAINT_BOUNDARY_CROSSFADE_SECONDS,
) -> Path:
    """Keep unrepainted audio bit-identical and punch the generated region in/out."""
    generated, generated_sr = sf.read(str(output_path), always_2d=True)
    source, source_sr = _read_audio_with_fallback(source_audio)
    if source_sr != generated_sr:
        source = np.asarray(resample_audio(source, int(source_sr), int(generated_sr)), dtype=np.float64)
        if source.ndim == 1:
            source = source[:, None]
    frame_delta = abs(source.shape[0] - generated.shape[0])
    max_delta = max(16, int(round(0.01 * generated_sr)))
    if frame_delta > max_delta:
        raise EngineUnavailable("ACE-Step repaint output does not match the source audio timing")
    source = _repaint_source_channels(source, generated.shape[1])
    frame_count = source.shape[0]
    if generated.shape[0] > frame_count:
        generated = generated[:frame_count]
    elif generated.shape[0] < frame_count:
        tail_fill = source[generated.shape[0]:].astype(generated.dtype, copy=False)
        generated = np.vstack([generated, tail_fill])
    start_frame = max(0, min(frame_count, int(round(float(start_s) * generated_sr))))
    end_frame = frame_count if float(end_s) < 0 else max(start_frame, min(frame_count, int(round(float(end_s) * generated_sr))))
    if end_frame <= start_frame:
        raise ValueError("repaint end must be greater than start")

    result = source.astype(np.float64, copy=True)
    source64 = source.astype(np.float64, copy=False)
    generated64 = generated.astype(np.float64, copy=True)
    outside_parts_src = []
    outside_parts_gen = []
    if start_frame > 0:
        outside_parts_src.append(source64[:start_frame])
        outside_parts_gen.append(generated64[:start_frame])
    if end_frame < frame_count:
        outside_parts_src.append(source64[end_frame:])
        outside_parts_gen.append(generated64[end_frame:])
    if outside_parts_src:
        src_ref = np.vstack(outside_parts_src)
        gen_ref = np.vstack(outside_parts_gen)
        src_rms = float(np.sqrt(np.mean(src_ref * src_ref)))
        gen_rms = float(np.sqrt(np.mean(gen_ref * gen_ref)))
        if src_rms > 1e-4 and gen_rms > 1e-4:
            cos_sim = float(np.mean(src_ref * gen_ref)) / (src_rms * gen_rms)
            if cos_sim > 0.85:
                gain_match = max(0.25, min(4.0, src_rms / gen_rms))
                if abs(gain_match - 1.0) > 0.02:
                    generated64[start_frame:end_frame] *= gain_match
    result[start_frame:end_frame] = generated64[start_frame:end_frame]
    repaint_frames = end_frame - start_frame
    fade_frames = min(int(round(fade_seconds * generated_sr)), max(0, repaint_frames // 4))
    if fade_frames > 1:
        weights = np.linspace(0.0, 1.0, fade_frames, dtype=np.float64)[:, None]
        wet = np.sin(weights * np.pi / 2.0)
        dry = np.cos(weights * np.pi / 2.0)
        if start_frame > 0:
            stop = start_frame + fade_frames
            result[start_frame:stop] = generated64[start_frame:stop] * wet + source64[start_frame:stop] * dry
        if end_frame < frame_count:
            start = end_frame - fade_frames
            result[start:end_frame] = generated64[start:end_frame] * wet[::-1] + source64[start:end_frame] * dry[::-1]
    repainted_region = result[start_frame:end_frame]
    if repainted_region.size and float(np.max(np.abs(repainted_region))) > 0.999:
        result[start_frame:end_frame] = np.clip(repainted_region, -0.999, 0.999)
    subtype = sf.info(str(output_path)).subtype
    _atomic_write_wav(output_path, result, generated_sr, subtype=subtype or "PCM_24")
    return output_path


def _validate_acestep_wav(path: Path, *, check_silence: bool = True, silent_threshold: float = 1e-6) -> None:
    try:
        data, _ = sf.read(str(path), always_2d=True)
    except Exception as exc:
        raise EngineUnavailable(f"ACE-Step output is unreadable: {exc}") from exc
    if data.size == 0 or not np.isfinite(data).all():
        raise EngineUnavailable("ACE-Step generated non-finite or empty audio output")
    if check_silence and float(np.max(np.abs(data))) <= silent_threshold:
        raise EngineUnavailable("ACE-Step generated silent all-zero audio output")


def uses_pre_ampere_cuda(device: str) -> bool:
    """Return whether an auto/CUDA request resolves to a pre-Ampere NVIDIA or pre-RDNA3 ROCm GPU."""
    if device not in {"auto", "cuda"}:
        return False
    from bdf_studio.core.engine_env import is_isolated_engine_python, probe_torch_device_capability

    if is_isolated_engine_python():
        cap_major, is_rocm = probe_torch_device_capability()
        if cap_major is None:
            return False
        return cap_major < 11 if is_rocm else cap_major < 8
    try:
        import torch

        if not torch.cuda.is_available():
            return False
        cap_major = int(torch.cuda.get_device_capability(0)[0])
        if is_torch_rocm_runtime():
            return cap_major < 11
        return cap_major < 8
    except Exception as exc:
        logger.debug("Pre-Ampere CUDA probe skipped in parent process (%s); runner subprocess will verify", exc)
        return False


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if value is None:
        return '""'
    return json.dumps(str(value), ensure_ascii=False)


def write_toml(path: Path, data: dict[str, Any]) -> None:
    lines = [f"{key} = {_toml_value(value)}" for key, value in data.items() if value is not None]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class ACEStepEngine:
    """Production adapter for the real ACE-Step 1.5 CLI/runtime."""

    def __init__(
        self,
        repo_path: Path | None = None,
        device: str = "auto",
        vram: VRAMManager | None = None,
        *,
        idle_timeout_s: float | None = None,
        warm_worker: bool | None = None,
    ):
        self._explicit_repo = repo_path is not None
        self.repo = Path(strip_windows_verbatim_prefix((repo_path or acestep_repo_path()).resolve()))
        self.device = device
        self.vram = vram or vram_manager
        self._vram_owner_id = f"acestep:{uuid.uuid4().hex}"
        self._warm_worker_override = warm_worker
        self.last_stage_timings_ms: dict[str, float] = {}
        self._worker = AceStepWorkerManager(self.repo, device=self.device, idle_timeout_s=idle_timeout_s)
        if hasattr(self.vram, "register_eviction_hook"):
            worker = self._worker

            def _evict_worker(w=worker) -> None:
                w.unload()

            if self._vram_method_accepts(self.vram.register_eviction_hook, "owner_id"):
                self.vram.register_eviction_hook("ace-step-1.5", _evict_worker, owner_id=self._vram_owner_id, owner=self)
            else:
                self.vram.register_eviction_hook("ace-step-1.5", _evict_worker)

    @staticmethod
    def _vram_method_accepts(method: Any, param_name: str) -> bool:
        try:
            sig = inspect.signature(method)
        except (TypeError, ValueError):
            return False
        return param_name in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )

    def _should_use_warm_worker(self) -> bool:
        raw_env = str(env_get("BDF_STUDIO_ACESTEP_KEEP_WARM", "") or "").strip().lower()
        if raw_env in {"0", "false", "off", "no"}:
            return False
        if self._warm_worker_override is not None:
            return bool(self._warm_worker_override)
        if (env_get(ACESTEP_WORKER_BACKEND_ENV, "") or "").strip():
            return True
        if self.device == "cpu":
            return False
        return run_cancellable is _DEFAULT_RUN_CANCELLABLE

    def _warm_resident_gb(self, task_type: str) -> float:
        if not self._should_use_warm_worker() or not self._worker.is_alive():
            return 0.0
        status = self._worker.status()
        loaded_cfg = str(status.get("model_config") or "").lower()
        if not loaded_cfg:
            return 0.0
        # The resident worker frees its existing handler before switching between Turbo and
        # Base checkpoints in-place, so its currently occupied VRAM is always reclaimable.
        precision = str(status.get("last_precision") or "").lower()
        if precision == "fp32" or uses_pre_ampere_cuda(self.device):
            return round(ACESTEP_CUDA_ESTIMATED_GB * 0.8, 1)
        offload_mode = str(status.get("offload_mode") or "full").lower()
        if offload_mode == "none":
            return 7.8
        if offload_mode == "hybrid":
            return 6.4
        return 4.8

    def _sticky_offload_mode(self, task_type: str) -> str | None:
        if not self._should_use_warm_worker() or not self._worker.is_alive():
            return None
        status = self._worker.status()
        loaded_cfg = str(status.get("model_config") or "").lower()
        if not loaded_cfg:
            return None
        base_needed = task_type in BASE_MODEL_TASK_TYPES
        if ("base" in loaded_cfg) != base_needed:
            return None
        mode = str(status.get("offload_mode") or "").lower()
        return mode if mode in {"none", "hybrid", "full"} else None

    def _acquire_vram(
        self,
        estimated_gb: float,
        task_type: str,
        *,
        preferred_gb: float | None = None,
        cancellation: CancellationToken | None = None,
    ):
        resident_gb = self._warm_resident_gb(task_type)
        kwargs: dict[str, Any] = {"estimated_gb": estimated_gb}
        try:
            sig = inspect.signature(self.vram.acquire)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if resident_gb > 0.0 and ("already_resident_gb" in sig.parameters or has_var_kw):
                kwargs["already_resident_gb"] = resident_gb
            if preferred_gb is not None and ("preferred_gb" in sig.parameters or has_var_kw):
                kwargs["preferred_gb"] = preferred_gb
            if cancellation is not None and ("cancel_check" in sig.parameters or has_var_kw):
                kwargs["cancel_check"] = lambda: cancellation.cancelled
            if "owner_id" in sig.parameters or has_var_kw:
                kwargs["owner_id"] = self._vram_owner_id
        except (TypeError, ValueError):
            pass
        return self.vram.acquire("ace-step-1.5", **kwargs)

    def worker_status(self) -> dict[str, Any]:
        return {**self._worker.status(), "enabled": self._should_use_warm_worker()}

    def unload_worker(self) -> bool:
        return self._worker.unload()

    def refresh_repo_from_env(self) -> None:
        self._worker.unload()
        if not self._explicit_repo:
            new_repo = Path(strip_windows_verbatim_prefix(acestep_repo_path().resolve()))
            self.repo = new_repo
            self._worker.repo = new_repo

    def shutdown(self) -> None:
        self._worker.unload()
        if hasattr(self.vram, "unregister_eviction_hook"):
            if self._vram_method_accepts(self.vram.unregister_eviction_hook, "owner_id"):
                self.vram.unregister_eviction_hook("ace-step-1.5", owner_id=self._vram_owner_id)
            else:
                self.vram.unregister_eviction_hook("ace-step-1.5")

    def _require(self) -> None:
        if not (self.repo / "cli.py").exists() or not (self.repo / "acestep/inference.py").exists():
            raise EngineUnavailable(
                f"ACE-Step 1.5 source is missing at {self.repo}; run scripts/bootstrap_models.py"
            )

    def _run_generation(
        self,
        config: dict[str, Any],
        output_path: Path,
        cancellation: CancellationToken | None = None,
        progress=None,
        fit_duration: float | None = None,
        *,
        fit_output_duration: bool = True,
    ) -> Path:
        self._require()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="bdf-studio-acestep-") as tmp:
            tmpdir = Path(tmp)
            save_dir = tmpdir / "out"
            save_dir.mkdir()
            task_type = str(config.get("task_type") or "text2music")
            clean_repo = strip_windows_verbatim_prefix(self.repo)
            clean_checkpoints = strip_windows_verbatim_prefix(self.repo / "checkpoints")
            clean_save_dir = strip_windows_verbatim_prefix(save_dir)
            merged = {
                "project_root": clean_repo,
                "checkpoint_dir": clean_checkpoints,
                "device": self.device,
                "backend": "pt",
                "offload_to_cpu": True,
                "offload_dit_to_cpu": True,
                "save_dir": clean_save_dir,
                "audio_format": "wav",
                "batch_size": 1,
                "inference_steps": default_inference_steps_for_task(task_type),
                "guidance_scale": default_guidance_scale_for_task(task_type),
                "dcw_enabled": default_dcw_enabled_for_task(task_type),
                "seed": -1,
                "use_random_seed": True,
                "thinking": False,
                "use_cot_metas": False,
                "use_cot_caption": False,
                "use_cot_language": False,
                "use_constrained_decoding": False,
                "enable_normalization": True,
                "normalization_db": -1.0,
                "shift": default_shift_for_task(task_type),
            }
            merged.update(config)
            for path_key in ("project_root", "checkpoint_dir", "save_dir"):
                if merged.get(path_key):
                    merged[path_key] = strip_windows_verbatim_prefix(merged[path_key])
            explicit_offload = ("offload_to_cpu" in config) or ("offload_dit_to_cpu" in config)
            explicit_raw_offload: str | None = None
            if explicit_offload:
                if not bool(merged.get("offload_to_cpu", True)) and not bool(merged.get("offload_dit_to_cpu", True)):
                    explicit_raw_offload = "none"
                elif bool(merged.get("offload_to_cpu", True)) and not bool(merged.get("offload_dit_to_cpu", True)):
                    explicit_raw_offload = "hybrid"
                else:
                    explicit_raw_offload = "full"
            min_estimated_gb, preferred_gb = resolve_acestep_estimated_vram_gb(
                self.device,
                raw_offload=explicit_raw_offload,
                precision=config.get("precision"),
            )
            for audio_key in ("src_audio", "reference_audio"):
                if merged.get(audio_key):
                    merged[audio_key] = strip_windows_verbatim_prefix(Path(str(merged[audio_key])).expanduser().resolve())
            config_path = tmpdir / "generation.json"
            config_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")

            def _apply_adaptive_offload(*, use_sticky: bool) -> None:
                if explicit_offload:
                    return
                avail_gb: float | None = None
                if hasattr(self.vram, "available_gb"):
                    try:
                        avail_gb = float(self.vram.available_gb())
                    except Exception:
                        avail_gb = None
                effective_free = (avail_gb + self._warm_resident_gb(task_type)) if (avail_gb is not None and use_sticky) else avail_gb
                sticky = self._sticky_offload_mode(task_type) if use_sticky else None
                _mode, offload_cpu, offload_dit = resolve_acestep_offload_mode(
                    self.device,
                    available_gb=effective_free,
                    precision=config.get("precision"),
                    sticky_mode=sticky,
                )
                merged["offload_to_cpu"] = offload_cpu
                merged["offload_dit_to_cpu"] = offload_dit

            if self._should_use_warm_worker():
                try:
                    with self._acquire_vram(min_estimated_gb, task_type, preferred_gb=preferred_gb, cancellation=cancellation):
                        _apply_adaptive_offload(use_sticky=True)
                        if progress:
                            progress(0.2, "running warm ACE-Step 1.5 worker")
                        reply = self._worker.request(
                            {"op": "generate", "config": merged},
                            cancellation=cancellation,
                        )
                    try:
                        src_wav = Path(str(reply["output_path"]))
                        if not src_wav.exists():
                            raise EngineUnavailable("ACE-Step warm worker completed without writing an audio file")
                        _validate_acestep_wav(src_wav, check_silence=True)
                        atomic_copy_file(src_wav, output_path)
                        if fit_output_duration:
                            fit_audio_duration(
                                output_path,
                                fit_duration if fit_duration is not None else _target_duration_seconds(merged),
                            )
                        self.last_stage_timings_ms = dict(reply.get("stage_timings_ms") or {})
                    finally:
                        self._worker.finish_activity()
                    if progress:
                        progress(0.9, "finalizing ACE-Step output")
                    return output_path
                except AceStepWorkerProtocolError as exc:
                    logger.warning("ACE-Step warm worker fallback to subprocess (%s)", exc)
                    self._worker.unload()
            from bdf_studio.core.engine_env import engine_python_executable, engine_subprocess_env

            clean_repo = strip_windows_verbatim_prefix(self.repo)
            clean_checkpoints = strip_windows_verbatim_prefix(self.repo / "checkpoints")
            clean_python = engine_python_executable()
            clean_config_path = strip_windows_verbatim_prefix(config_path)
            env = engine_subprocess_env(extra_paths=(clean_repo,), include_cache_dirs=True)
            env.setdefault("ACESTEP_CHECKPOINTS_DIR", clean_checkpoints)
            apply_rocm_subprocess_env(env)
            forced_dtype, _prec_label = resolve_acestep_precision(self.device, config.get("precision"))
            if forced_dtype:
                env.setdefault("ACESTEP_DTYPE", forced_dtype)
            cmd = [clean_python, "-m", "bdf_studio.engines._acestep_runner", "--config", clean_config_path]
            if progress:
                progress(0.16, "waiting for ACE-Step VRAM slot")
            with self._acquire_vram(min_estimated_gb, task_type, preferred_gb=preferred_gb, cancellation=cancellation):
                _apply_adaptive_offload(use_sticky=False)
                config_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
                if progress:
                    progress(0.22, "running ACE-Step 1.5 inference")
                raw_timeout = (env_get("BDF_STUDIO_ACESTEP_TIMEOUT_S", "") or "").strip()
                try:
                    cold_timeout = float(raw_timeout) if raw_timeout else 900.0
                    if not math.isfinite(cold_timeout) or cold_timeout <= 0.0:
                        cold_timeout = 900.0
                except ValueError:
                    cold_timeout = 900.0
                try:
                    proc = run_cancellable(
                        cmd,
                        cancellation,
                        cwd=clean_repo,
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=cold_timeout,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise EngineUnavailable(f"ACE-Step generation timed out after {int(cold_timeout)}s") from exc
            if proc.returncode != 0:
                from bdf_studio.core.desktop_logging import redact_log_text

                raw_tail = (proc.stdout or "")[-6000:]
                lines = [ln.strip() for ln in raw_tail.splitlines() if ln.strip() and not ln.strip().startswith(("File ", "Traceback"))]
                tail = redact_log_text(lines[-1])[:360] if lines else f"exit code {proc.returncode}"
                raise EngineUnavailable(f"ACE-Step generation failed: {tail}")
            candidates = sorted(save_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
            if progress:
                progress(0.78, "collecting ACE-Step output")
            if not candidates:
                from bdf_studio.core.desktop_logging import redact_log_text

                raw_tail = (proc.stdout or "")[-6000:]
                lines = [ln.strip() for ln in raw_tail.splitlines() if ln.strip() and not ln.strip().startswith(("File ", "Traceback"))]
                tail = redact_log_text(lines[-1])[:360] if lines else "no output file produced"
                raise EngineUnavailable(f"ACE-Step completed without a wav output: {tail}")
            _validate_acestep_wav(candidates[0], check_silence=(run_cancellable is _DEFAULT_RUN_CANCELLABLE))
            atomic_copy_file(candidates[0], output_path)
            if fit_output_duration:
                fit_audio_duration(output_path, fit_duration if fit_duration is not None else _target_duration_seconds(merged))
        return output_path

    def vocal_to_bgm(self, vocal_audio: Path, output_path: Path, caption: str, duration: float, bpm: float, cancellation: CancellationToken | None = None, progress=None, track_classes: list[str] | tuple[str, ...] | str | None = None) -> Path:
        if not vocal_audio.exists():
            raise FileNotFoundError(vocal_audio)
        dur_value = float(duration)
        bpm_value = float(bpm)
        if not math.isfinite(dur_value) or dur_value <= 0.0:
            raise ValueError("duration must be a finite positive number")
        if not math.isfinite(bpm_value) or bpm_value <= 0.0 or round(bpm_value) < 1:
            raise ValueError("bpm must be a finite positive number")
        tracks = normalize_complete_track_classes(track_classes)
        track_instruction = "Complete the input track with " + " | ".join(name.upper() for name in tracks) + ":"
        return self._run_generation(
            {
                # ACE-Step's vocal-to-BGM workflow is the base-model `complete` task:
                # the source vocal is the partial track and the model adds mixed accompaniment.
                "task_type": "complete",
                "src_audio": str(vocal_audio),
                "instruction": track_instruction,
                "complete_tracks": ",".join(tracks),
                "caption": caption or "professional accompaniment matching the vocal melody",
                "lyrics": "",
                "duration": round(dur_value, 2),
                "bpm": round(bpm_value),
            },
            output_path,
            cancellation,
            progress,
        )

    def instrument_layer(self, source_audio: Path, output_path: Path, track_name: str, caption: str, duration: float, bpm: float, lyrics: str = "", custom_instrument: str | None = None, repaint_start_s: float | None = None, repaint_end_s: float | None = None, cancellation: CancellationToken | None = None, progress=None) -> Path:
        if not source_audio.exists():
            raise FileNotFoundError(source_audio)
        custom_text = normalize_custom_instrument_text(custom_instrument) if custom_instrument is not None else ""
        track = custom_text if custom_text else normalize_instrument_track_name(track_name)
        vocal_layer = not custom_text and track in {"vocals", "backing_vocals"}
        lyric_text = (lyrics or "").strip()
        if vocal_layer and not lyric_text:
            raise ValueError("vocal layer generation requires lyrics")
        if not vocal_layer and lyric_text:
            raise ValueError("lyrics apply only to vocals/backing_vocals lego layers")
        base_caption = caption or ("musically coherent " + track.replace("_", " ") + " layer")
        model_caption = (custom_text + ", " + base_caption) if custom_text else base_caption
        if len(model_caption) > 512:
            raise ValueError("combined custom-instrument/style caption must be at most 512 characters")
        dur_value = float(duration)
        bpm_value = float(bpm)
        if not math.isfinite(dur_value) or dur_value <= 0.0:
            raise ValueError("duration must be a finite positive number")
        if not math.isfinite(bpm_value) or bpm_value <= 0.0 or round(bpm_value) < 1:
            raise ValueError("bpm must be a finite positive number")
        repaint_start = 0.0 if repaint_start_s is None else float(repaint_start_s)
        repaint_end = -1.0 if repaint_end_s is None else float(repaint_end_s)
        if not math.isfinite(repaint_start) or (repaint_start < 0.0 and repaint_start != -1.0):
            raise ValueError("repaint_start_s must be finite and >= 0 (or -1)")
        if not math.isfinite(repaint_end) or (repaint_end != -1.0 and repaint_end <= repaint_start):
            raise ValueError("repaint_end_s must be finite and > repaint_start_s (or -1)")
        if repaint_start == -1.0 and repaint_end != -1.0:
            raise ValueError("repaint_start_s cannot be -1 when repaint_end_s is explicit")
        return self._run_generation(
            {
                # ACE-Step lego emits only the requested new track, not a full mix.
                # Upstream direct conditioning passes params.caption/params.lyrics and the
                # instruction straight to DiT. Upstream CLI's --lego_track exists only to
                # format this same instruction template; GenerationParams has no structured
                # track field, so the track identity is carried by the instruction text here.
                "task_type": "lego",
                "src_audio": str(source_audio),
                "instruction": "Generate the " + track.upper() + " track based on the audio context:",
                "chunk_mask_mode": "explicit",
                "repainting_start": repaint_start,
                "repainting_end": repaint_end,
                "caption": model_caption,
                "instrumental": not vocal_layer,
                "lyrics": lyric_text if vocal_layer else "[Instrumental]",
                "duration": dur_value,
                "bpm": round(bpm_value),
            },
            output_path,
            cancellation,
            progress,
        )


    def extract_stem(self, source_audio: Path, output_path: Path, track_name: str, cancellation: CancellationToken | None = None, progress=None) -> Path:
        if not source_audio.exists():
            raise FileNotFoundError(source_audio)
        track = normalize_extract_track_name(track_name)
        return self._run_generation(
            {
                # ACE-Step extract emits only the requested stem. Do not provide a
                # conflicting caption; upstream warns that LM captions can make DiT
                # reconstruct the input instead of extracting the stem.
                "task_type": "extract",
                "src_audio": str(source_audio),
                "instruction": "Extract the " + track.upper() + " track from the audio:",
                "extract_track": track,
                "instrumental": track not in {"vocals", "backing_vocals"},
                "lyrics": "[Instrumental]" if track not in {"vocals", "backing_vocals"} else "",
            },
            output_path,
            cancellation,
            progress,
        )


    def cover_generate(self, source_audio: Path, output_path: Path, caption: str, cover_strength: float, lyrics: str = "", cover_noise_strength: float = 0.0, bpm: int | None = None, keyscale: str = "", cancellation: CancellationToken | None = None, progress=None) -> Path:
        if not source_audio.exists():
            raise FileNotFoundError(source_audio)
        strength = float(cover_strength)
        if not 0.0 <= strength <= 1.0:
            raise ValueError("ACE-Step cover strength must be between 0.0 and 1.0")
        noise_strength = float(cover_noise_strength)
        if not 0.0 <= noise_strength <= 1.0:
            raise ValueError("ACE-Step cover noise strength must be between 0.0 and 1.0")
        bpm_int: int | None = None
        if bpm is not None:
            bpm_value = float(bpm)
            if not math.isfinite(bpm_value) or bpm_value <= 0.0 or round(bpm_value) < 1:
                raise ValueError("bpm must be a finite positive number")
            bpm_int = round(bpm_value)
        lyric_text = (lyrics or "").strip()
        return self._run_generation(
            {
                # Cover returns a full-length transformed performance/song, not an
                # isolated stem and not a voice conversion. Duration is locked upstream.
                "task_type": "cover",
                "src_audio": str(source_audio),
                "caption": caption or "faithful musical cover preserving the source structure",
                "audio_cover_strength": round(strength, 3),
                # Melody/noise retention is the upstream knob whose documented
                # high end means closest to the source audio.
                "cover_noise_strength": round(noise_strength, 3),
                "instrumental": not bool(lyric_text),
                "lyrics": lyric_text or "[Instrumental]",
                # Project-derived tempo/key conditioning. Empty keyscale means the
                # detector found no confident tonal centre; upstream treats empty as
                # unspecified rather than as a fabricated key.
                **({"bpm": bpm_int} if bpm_int is not None else {}),
                **({"keyscale": str(keyscale)} if str(keyscale or "").strip() else {}),
            },
            output_path,
            cancellation,
            progress,
        )

    def repaint(self, source_audio: Path, output_path: Path, start_s: float, end_s: float, caption: str, lyrics: str = "", repaint_strength: float = 0.5, cancellation: CancellationToken | None = None, progress=None) -> Path:
        if not source_audio.exists():
            raise FileNotFoundError(source_audio)
        start_s = float(start_s)
        end_s = float(end_s)
        if not math.isfinite(start_s) or not math.isfinite(end_s):
            raise ValueError("repaint start and end must be finite numbers")
        if start_s < 0 and start_s != -1:
            raise ValueError("repaint start must be non-negative")
        if start_s == -1.0 and end_s != -1.0:
            raise ValueError("repaint start cannot be -1 when end is explicit")
        start_s = round(start_s, 3)
        end_s = round(end_s, 3)
        if end_s != -1.0 and end_s <= start_s:
            raise ValueError("repaint end must be greater than start")
        strength = float(repaint_strength)
        if not 0.0 <= strength <= 1.0:
            raise ValueError("repaint strength must be between 0.0 and 1.0")
        lyric_text = (lyrics or "").strip()
        rendered = self._run_generation(
            {
                "task_type": "repaint",
                "src_audio": str(source_audio),
                "repainting_start": start_s,
                "repainting_end": end_s,
                "chunk_mask_mode": "explicit",
                "repaint_mode": "balanced",
                "repaint_strength": round(strength, 3),
                "enable_normalization": False,
                "caption": caption or "seamlessly regenerate the selected region in the same musical style",
                "instrumental": not bool(lyric_text),
                "lyrics": lyric_text or "[Instrumental]",
            },
            output_path,
            cancellation,
            progress,
            fit_output_duration=False,
        )
        return composite_repaint_output(rendered, source_audio, start_s, end_s)

    def text_to_music(self, output_path: Path, caption: str, duration: float, bpm: float, lyrics: str = "[Instrumental]", cancellation: CancellationToken | None = None, progress=None) -> Path:
        requested_duration = float(duration)
        if not math.isfinite(requested_duration) or requested_duration <= 0.0 or requested_duration > 600.0:
            raise ValueError("duration must be a finite number within (0, 600] seconds")
        bpm = float(bpm)
        if not math.isfinite(bpm) or bpm <= 0.0 or round(bpm) < 1:
            raise ValueError("bpm must be a finite positive number")
        generation_duration = safe_text2music_generation_duration(requested_duration)
        return self._run_generation(
            {
                "task_type": "text2music",
                "caption": caption,
                "lyrics": lyrics,
                "instrumental": lyrics.strip().lower() == "[instrumental]",
                # Generate at the documented upstream minimum, then fit below.
                # Direct sub-10s text2music calls can collapse into DC/noise.
                "duration": round(generation_duration, 2),
                "bpm": round(bpm),
            },
            output_path,
            cancellation,
            progress,
            fit_duration=requested_duration,
        )
