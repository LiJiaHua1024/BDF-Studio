from __future__ import annotations

import inspect
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from bdf_studio.core.audio import resample_audio
from bdf_studio.core.platform_utils import env_get, utf8_subprocess_env

from .acestep_worker import (
    ACESTEP_WORKER_BACKEND_ENV,
    AceStepWorkerManager,
    AceStepWorkerProtocolError,
)
from .base import EngineUnavailable
from .downloader import external_dir
from .processes import CancellationToken, run_cancellable
from .vram import VRAMManager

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
# Physical Tesla T4 validation measured a 10366 MiB CUDA process peak for a full-length
# complete/vocal2bgm generation. Reserve a small margin instead of the old 4 GB
# placeholder so cooperating OpenACE processes do not overcommit 12-16 GB cards.
ACESTEP_CUDA_ESTIMATED_GB = 10.5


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
            return None
    return None


def fit_audio_duration(path: Path, target_seconds: float | None) -> None:
    """Trim or zero-pad generated audio to the requested production duration."""
    if target_seconds is None or target_seconds <= 0:
        return
    audio, sample_rate = sf.read(str(path), always_2d=True)
    target_frames = int(round(target_seconds * sample_rate))
    if target_frames <= 0 or audio.shape[0] == target_frames:
        return
    if audio.shape[0] > target_frames:
        audio = audio[:target_frames]
    else:
        audio = np.pad(audio, ((0, target_frames - audio.shape[0]), (0, 0)), mode="constant")
    sf.write(str(path), audio, sample_rate, subtype="PCM_24")


REPAINT_BOUNDARY_CROSSFADE_SECONDS = 0.08


def _repaint_source_channels(source: np.ndarray, channels: int) -> np.ndarray:
    if source.shape[1] == channels:
        return source
    if source.shape[1] == 1:
        return np.repeat(source, channels, axis=1)
    if channels == 1:
        return source.mean(axis=1, keepdims=True)
    return source[:, :channels]


def composite_repaint_output(
    output_path: Path,
    source_audio: Path,
    start_s: float,
    end_s: float,
    fade_seconds: float = REPAINT_BOUNDARY_CROSSFADE_SECONDS,
) -> Path:
    """Keep unrepainted audio bit-identical and punch the generated region in/out."""
    generated, generated_sr = sf.read(str(output_path), always_2d=True)
    source, source_sr = sf.read(str(source_audio), always_2d=True)
    if source_sr != generated_sr:
        source = np.asarray(resample_audio(source, int(source_sr), int(generated_sr)), dtype=np.float64)
        if source.ndim == 1:
            source = source[:, None]
    frame_delta = abs(source.shape[0] - generated.shape[0])
    max_delta = max(16, int(round(0.01 * generated_sr)))
    if frame_delta > max_delta:
        raise EngineUnavailable("ACE-Step repaint output does not match the source audio timing")
    if source.shape[0] > generated.shape[0]:
        source = source[:generated.shape[0]]
    elif source.shape[0] < generated.shape[0]:
        pad = np.zeros((generated.shape[0] - source.shape[0], source.shape[1]), dtype=source.dtype)
        source = np.vstack([source, pad])
    source = _repaint_source_channels(source, generated.shape[1])
    frame_count = generated.shape[0]
    start_frame = max(0, min(frame_count, int(round(float(start_s) * generated_sr))))
    end_frame = frame_count if float(end_s) < 0 else max(start_frame, min(frame_count, int(round(float(end_s) * generated_sr))))
    if end_frame <= start_frame:
        raise ValueError("repaint end must be greater than start")

    result = generated.astype(np.float64, copy=True)
    source64 = source.astype(np.float64, copy=False)
    generated64 = generated.astype(np.float64, copy=False)
    result[:start_frame] = source64[:start_frame]
    result[end_frame:] = source64[end_frame:]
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
    subtype = sf.info(str(output_path)).subtype
    sf.write(str(output_path), result, generated_sr, subtype=subtype or "PCM_24")
    return output_path


def uses_pre_ampere_cuda(device: str) -> bool:
    """Return whether an auto/CUDA request resolves to a pre-Ampere NVIDIA GPU."""
    if device not in {"auto", "cuda"}:
        return False
    try:
        import torch

        return bool(torch.cuda.is_available() and torch.cuda.get_device_capability(0)[0] < 8)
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
        self.repo = (repo_path or acestep_repo_path()).resolve()
        self.device = device
        self.vram = vram or VRAMManager()
        self._warm_worker_override = warm_worker
        self.last_stage_timings_ms: dict[str, float] = {}
        self._worker = AceStepWorkerManager(self.repo, device=self.device, idle_timeout_s=idle_timeout_s)
        if hasattr(self.vram, "register_eviction_hook"):
            self.vram.register_eviction_hook("ace-step-1.5", self.unload_worker)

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
        loaded_cfg = str(self._worker.status().get("model_config") or "").lower()
        base_needed = task_type in BASE_MODEL_TASK_TYPES
        if not loaded_cfg or ("base" in loaded_cfg) == base_needed:
            return round(ACESTEP_CUDA_ESTIMATED_GB * 0.8, 1)
        return 0.0

    def _acquire_vram(self, estimated_gb: float, task_type: str):
        resident_gb = self._warm_resident_gb(task_type)
        if resident_gb > 0.0:
            try:
                sig = inspect.signature(self.vram.acquire)
                if "already_resident_gb" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    return self.vram.acquire(
                        "ace-step-1.5",
                        estimated_gb=estimated_gb,
                        already_resident_gb=resident_gb,
                    )
            except (TypeError, ValueError):
                pass
        return self.vram.acquire("ace-step-1.5", estimated_gb=estimated_gb)

    def worker_status(self) -> dict[str, Any]:
        return {**self._worker.status(), "enabled": self._should_use_warm_worker()}

    def unload_worker(self) -> bool:
        return self._worker.unload()

    def shutdown(self) -> None:
        self._worker.unload()
        if hasattr(self.vram, "unregister_eviction_hook"):
            self.vram.unregister_eviction_hook("ace-step-1.5")

    def _require(self) -> None:
        if not (self.repo / "cli.py").exists() or not (self.repo / "acestep/inference.py").exists():
            raise EngineUnavailable(
                f"ACE-Step 1.5 source is missing at {self.repo}; run scripts/bootstrap_models.py"
            )

    def _run_generation(self, config: dict[str, Any], output_path: Path, cancellation: CancellationToken | None = None, progress=None, fit_duration: float | None = None) -> Path:
        self._require()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="openace-acestep-") as tmp:
            tmpdir = Path(tmp)
            save_dir = tmpdir / "out"
            save_dir.mkdir()
            task_type = str(config.get("task_type") or "text2music")
            merged = {
                "project_root": str(self.repo),
                "checkpoint_dir": str(self.repo / "checkpoints"),
                "device": self.device,
                "backend": "pt",
                "offload_to_cpu": True,
                "offload_dit_to_cpu": True,
                "save_dir": str(save_dir),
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
            for audio_key in ("src_audio", "reference_audio"):
                if merged.get(audio_key):
                    merged[audio_key] = str(Path(str(merged[audio_key])).expanduser().resolve())
            config_path = tmpdir / "generation.json"
            config_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
            if self._should_use_warm_worker():
                try:
                    with self._acquire_vram(ACESTEP_CUDA_ESTIMATED_GB, task_type):
                        if progress:
                            progress(0.2, "running warm ACE-Step 1.5 worker")
                        reply = self._worker.request(
                            {"op": "generate", "config": merged},
                            cancellation=cancellation,
                        )
                    src_wav = Path(str(reply["output_path"]))
                    if not src_wav.exists():
                        raise EngineUnavailable("ACE-Step warm worker completed without writing an audio file")
                    shutil.copy2(src_wav, output_path)
                    fit_audio_duration(output_path, fit_duration or _target_duration_seconds(merged))
                    self.last_stage_timings_ms = dict(reply.get("stage_timings_ms") or {})
                    self._worker.finish_activity()
                    if progress:
                        progress(0.9, "finalizing ACE-Step output")
                    return output_path
                except AceStepWorkerProtocolError as exc:
                    logger.warning("ACE-Step warm worker fallback to subprocess (%s)", exc)
                    self._worker.unload()
            env = utf8_subprocess_env()
            openace_root = Path(__file__).resolve().parents[2]
            env["PYTHONPATH"] = os.pathsep.join(
                part for part in (str(self.repo), str(openace_root), env.get("PYTHONPATH", "")) if part
            )
            env.setdefault("ACESTEP_CHECKPOINTS_DIR", str(self.repo / "checkpoints"))
            if uses_pre_ampere_cuda(self.device):
                env.setdefault("ACESTEP_DTYPE", "float32")
            cmd = [sys.executable, "-m", "bdf_studio.engines._acestep_runner", "--config", str(config_path)]
            if progress:
                progress(0.16, "waiting for ACE-Step VRAM slot")
            with self.vram.acquire("ace-step-1.5", estimated_gb=ACESTEP_CUDA_ESTIMATED_GB):
                if progress:
                    progress(0.22, "running ACE-Step 1.5 inference")
                proc = run_cancellable(
                    cmd,
                    cancellation,
                    cwd=self.repo,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            if proc.returncode != 0:
                raise EngineUnavailable("ACE-Step generation failed:\n" + proc.stdout[-6000:])
            candidates = sorted(save_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
            if progress:
                progress(0.78, "collecting ACE-Step output")
            if not candidates:
                raise EngineUnavailable("ACE-Step completed without a wav output; CLI output tail:\n" + proc.stdout[-6000:])
            shutil.copyfile(candidates[0], output_path)
            fit_audio_duration(output_path, fit_duration if fit_duration is not None else _target_duration_seconds(merged))
        return output_path

    def vocal_to_bgm(self, vocal_audio: Path, output_path: Path, caption: str, duration: float, bpm: float, cancellation: CancellationToken | None = None, progress=None, track_classes: list[str] | tuple[str, ...] | str | None = None) -> Path:
        if not vocal_audio.exists():
            raise FileNotFoundError(vocal_audio)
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
                "duration": round(duration, 2),
                "bpm": round(bpm),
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
        repaint_start = 0.0 if repaint_start_s is None else float(repaint_start_s)
        repaint_end = -1 if repaint_end_s is None else float(repaint_end_s)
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
                "duration": float(duration),
                "bpm": round(bpm),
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
                **({"bpm": int(bpm)} if bpm else {}),
                **({"keyscale": str(keyscale)} if str(keyscale or "").strip() else {}),
            },
            output_path,
            cancellation,
            progress,
        )

    def repaint(self, source_audio: Path, output_path: Path, start_s: float, end_s: float, caption: str, lyrics: str = "", repaint_strength: float = 0.5, cancellation: CancellationToken | None = None, progress=None) -> Path:
        if not source_audio.exists():
            raise FileNotFoundError(source_audio)
        if end_s != -1 and end_s <= start_s:
            raise ValueError("repaint end must be greater than start")
        strength = float(repaint_strength)
        if not 0.0 <= strength <= 1.0:
            raise ValueError("repaint strength must be between 0.0 and 1.0")
        lyric_text = (lyrics or "").strip()
        rendered = self._run_generation(
            {
                "task_type": "repaint",
                "src_audio": str(source_audio),
                "repainting_start": round(start_s, 3),
                "repainting_end": round(end_s, 3),
                "chunk_mask_mode": "explicit",
                "repaint_mode": "balanced",
                "repaint_strength": round(strength, 3),
                "caption": caption or "seamlessly regenerate the selected region in the same musical style",
                "instrumental": not bool(lyric_text),
                "lyrics": lyric_text or "[Instrumental]",
            },
            output_path,
            cancellation,
            progress,
        )
        return composite_repaint_output(rendered, source_audio, start_s, end_s)

    def text_to_music(self, output_path: Path, caption: str, duration: float, bpm: float, lyrics: str = "[Instrumental]", cancellation: CancellationToken | None = None, progress=None) -> Path:
        requested_duration = float(duration)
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
