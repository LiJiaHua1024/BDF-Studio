"""Persistent zero-shot reference voice library."""
from __future__ import annotations

import builtins
import json
import math
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

import numpy as np
import soundfile as sf
from pydantic import BaseModel

from bdf_studio.core.audio import check_audio_file_budget
from bdf_studio.core.models import new_id
from bdf_studio.core.platform_utils import (
    atomic_write_text,
    exclusive_file_lock,
    read_text_shared,
    sanitize_filename_component,
)

UNISON_PRESET_LANGUAGES = {"zh", "en", "mixed", "mixed-yue", "yue"}

AUDIO_SUFFIXES = {".wav", ".flac", ".aiff", ".aif", ".ogg", ".mp3"}


class VoiceProfile(BaseModel):
    id: str
    name: str
    path: str
    created_at: float
    duration_seconds: float = 0.0
    sample_rate: int = 0
    channels: int = 0
    size_bytes: int = 0
    peak_level: float = 0.0
    clipping_ratio: float = 0.0
    rms_dbfs: float = -120.0
    silence_ratio: float = 1.0
    voiced_seconds: float = 0.0
    quality_warnings: list[str] = []
    source_voice_id: str | None = None
    trim_start_seconds: float | None = None
    trim_end_seconds: float | None = None
    origin: str = "custom"
    native_language: str | None = None
    tags: list[str] = []
    license_label: str | None = None
    pitch_range_low_midi: float | None = None
    pitch_range_high_midi: float | None = None
    pitch_median_midi: float | None = None



class UnisonPresetVoice(BaseModel):
    voice_id: str
    reference_voice_path: str | None = None
    gain: float = 1.0


class UnisonPreset(BaseModel):
    id: str
    name: str
    tags: list[str] = []
    language: str = "zh"
    created_at: float
    updated_at: float
    offset_ms: float = 12.0
    spread: float = 0.5
    voices: list[UnisonPresetVoice] = []
    storage_scope: str = "local"


def clean_unison_preset_tags(tags: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    for raw in tags or []:
        tag = str(raw).strip()
        if len(tag) > 32:
            raise ValueError("unison preset tags must be at most 32 characters")
        if tag and tag not in cleaned:
            cleaned.append(tag)
    if len(cleaned) > 12:
        raise ValueError("unison preset supports at most 12 tags")
    return cleaned


def validate_unison_preset_fields(name: str, tags: list[str] | None, language: str, offset_ms: float, spread: float, voices: list[dict]) -> dict:
    cleaned_name = str(name).strip()
    if not cleaned_name:
        raise ValueError("unison preset name must not be empty")
    if len(cleaned_name) > 80:
        raise ValueError("unison preset name must be at most 80 characters")
    cleaned_language = str(language or "").strip()
    if cleaned_language not in UNISON_PRESET_LANGUAGES:
        raise ValueError("unison preset language must be one of: " + ", ".join(sorted(UNISON_PRESET_LANGUAGES)))
    offset = float(offset_ms)
    if not 0.0 <= offset <= 50.0:
        raise ValueError("unison preset offset must be within 0-50 ms")
    spread_value = float(spread)
    if not 0.0 <= spread_value <= 1.0:
        raise ValueError("unison preset spread must be normalized in [0, 1]")
    if not 1 <= len(voices) <= 8:
        raise ValueError("unison preset requires 1-8 voices")
    cleaned_voices = []
    for item in voices:
        voice_id = str(item.get("voice_id") or "").strip()
        if not voice_id:
            raise ValueError("unison preset voices require a voice id")
        gain = float(item.get("gain", 1.0))
        if not 0.0 <= gain <= 2.0:
            raise ValueError("unison preset voice gain must be within [0, 2]")
        reference = item.get("reference_voice_path")
        cleaned_voices.append({
            "voice_id": voice_id,
            "reference_voice_path": str(reference) if reference else None,
            "gain": gain,
        })
    return {
        "name": cleaned_name,
        "tags": clean_unison_preset_tags(tags),
        "language": cleaned_language,
        "offset_ms": offset,
        "spread": spread_value,
        "voices": [UnisonPresetVoice.model_validate(item) for item in cleaned_voices],
    }


PREMADE_VOICE_ROOT = Path(__file__).resolve().parents[1] / "resources" / "premade_voices"
PREMADE_VOICE_SOURCE = "premade-open-demo"
PREMADE_VOICE_LICENSE = "VocalSet (Wilkins et al., ISMIR 2018) · CC BY 4.0 · lossless studio dry vocal WAV"
DEFAULT_PREMADE_VOICE_ID = "premade-studio-female-en"
LEGACY_PREMADE_VOICE_ALIASES: dict[str, str] = {
    "premade-soulx-demo-zh": DEFAULT_PREMADE_VOICE_ID,
    "premade-soulx-demo-en": DEFAULT_PREMADE_VOICE_ID,
}


@lru_cache(maxsize=1)
def premade_voice_profiles() -> list[VoiceProfile]:
    """Return immutable bundled lossless studio dry vocal references.

    Derived from VocalSet (CC BY 4.0, public-domain "Row, Row, Row Your Boat"),
    conditioned to -18 dBFS active RMS as 44.1 kHz 16-bit mono PCM WAV so a fresh
    BDF Studio install can synthesize cross-lingually out of the box.
    """
    definitions = [
        (
            "premade-studio-female-en",
            "Studio Vocal · Female (Clear)",
            "studio_vocal_female_en.wav",
            "en",
            ["studio", "female", "lossless", "dry-vocal", "zero-shot"],
        ),
        (
            "premade-studio-male-en",
            "Studio Vocal · Male (Warm)",
            "studio_vocal_male_en.wav",
            "en",
            ["studio", "male", "lossless", "dry-vocal", "zero-shot"],
        ),
    ]
    profiles: list[VoiceProfile] = []
    for voice_id, name, filename, language, tags in definitions:
        path = PREMADE_VOICE_ROOT / filename
        if not path.exists():
            continue
        info = sf.info(str(path))
        duration = info.frames / float(info.samplerate)
        sample_rate = int(info.samplerate)
        quality = analyze_voice_quality(path, duration, sample_rate)
        profiles.append(VoiceProfile(
            id=voice_id,
            name=name,
            path=str(path.resolve()),
            created_at=0.0,
            duration_seconds=round(duration, 3),
            sample_rate=sample_rate,
            channels=int(info.channels),
            size_bytes=path.stat().st_size,
            origin=PREMADE_VOICE_SOURCE,
            native_language=language,
            tags=tags,
            license_label=PREMADE_VOICE_LICENSE,
            **quality,
        ))
    return profiles


def premade_voice_paths() -> set[Path]:
    """Resolve every bundled demo path allowed outside the mutable voice root."""
    return {Path(voice.path).resolve() for voice in premade_voice_profiles()}


def _estimate_vocal_pitch_range(mono: np.ndarray, sample_rate: int) -> dict[str, float | None]:
    """Estimate conservative comfort MIDI range (p10/p90/p50) via normalized autocorrelation."""
    empty: dict[str, float | None] = {
        "pitch_range_low_midi": None,
        "pitch_range_high_midi": None,
        "pitch_median_midi": None,
    }
    sr = int(sample_rate)
    if sr < 4000 or mono.size == 0:
        return empty
    frame_len = max(64, int(round(sr * 0.04)))
    hop = max(16, int(round(sr * 0.02)))
    if mono.size < frame_len:
        return empty
    min_lag = max(2, int(sr / 950.0))
    max_lag = min(frame_len - 2, int(sr / 75.0))
    if max_lag <= min_lag:
        return empty

    midi_values: list[float] = []
    for start in range(0, mono.size - frame_len + 1, hop):
        seg = mono[start:start + frame_len]
        seg_rms = float(np.sqrt(np.mean(seg ** 2)))
        if seg_rms <= 0.015:
            continue
        x = seg - float(np.mean(seg))
        sq = np.cumsum(x * x)
        total_sq = float(sq[-1])
        if total_sq <= 1e-9:
            continue
        ac = np.correlate(x, x, mode="full")[frame_len - 1:]
        ks = np.arange(min_lag, max_lag + 1)
        e_left = sq[frame_len - 1 - ks]
        e_right = total_sq - sq[ks - 1]
        denom = np.sqrt(np.maximum(e_left * e_right, 1e-12))
        lags = ac[min_lag:max_lag + 1] / denom
        if lags.size == 0:
            continue
        peak_val = float(np.max(lags))
        if peak_val < 0.45:
            continue
        # Pick the first major correlation peak rather than a subharmonic at 2*T0.
        threshold = max(0.45, 0.90 * peak_val)
        above = np.flatnonzero(lags >= threshold)
        if above.size == 0:
            continue
        first_idx = int(above[0])
        end_idx = first_idx + 1
        while end_idx < lags.size and lags[end_idx] >= threshold:
            end_idx += 1
        best_idx = first_idx + int(np.argmax(lags[first_idx:end_idx]))
        lag = float(min_lag + best_idx)
        if 0 < best_idx < lags.size - 1:
            y0, y1, y2 = float(lags[best_idx - 1]), float(lags[best_idx]), float(lags[best_idx + 1])
            denom_q = 2.0 * (y0 - 2.0 * y1 + y2)
            if abs(denom_q) > 1e-9:
                lag += max(-0.5, min(0.5, (y0 - y2) / denom_q))
        f0 = sr / lag
        if 70.0 <= f0 <= 1000.0:
            midi_values.append(69.0 + 12.0 * float(np.log2(f0 / 440.0)))

    if len(midi_values) < 5:
        return empty
    arr = np.asarray(midi_values, dtype=np.float64)
    return {
        "pitch_range_low_midi": round(float(np.percentile(arr, 10)), 1),
        "pitch_range_high_midi": round(float(np.percentile(arr, 90)), 1),
        "pitch_median_midi": round(float(np.percentile(arr, 50)), 1),
    }


def analyze_voice_quality(path: Path, duration: float, sample_rate: int, *, strict_decode: bool = False) -> dict:
    """Measure conservative reference-audio quality signals without judging model output."""
    check_audio_file_budget(path)
    try:
        data, sr = sf.read(str(path), always_2d=True, dtype="float32")
        mono = data.mean(axis=1, dtype=np.float64)
    except Exception as exc:
        if strict_decode:
            raise ValueError("reference voice is not readable audio") from exc
        return {
            "peak_level": 0.0,
            "clipping_ratio": 0.0,
            "rms_dbfs": -120.0,
            "silence_ratio": 1.0,
            "voiced_seconds": 0.0,
            "pitch_range_low_midi": None,
            "pitch_range_high_midi": None,
            "pitch_median_midi": None,
            "quality_warnings": ["audio quality analysis failed; verify the file manually before rendering"],
        }
    if mono.size == 0:
        mono = np.zeros(1, dtype=np.float64)
    peak = float(np.max(np.abs(mono)))
    clipping_ratio = float(np.mean(np.abs(mono) >= 0.999))
    rms = float(np.sqrt(np.mean(mono ** 2))) if mono.size else 0.0
    rms_dbfs = 20.0 * np.log10(max(rms, 1e-9))
    frame = max(1, int(round(sr * 0.02)))
    usable_frames = mono.size // frame
    if usable_frames:
        trimmed = mono[:usable_frames * frame].reshape(usable_frames, frame)
        frame_rms = np.sqrt(np.mean(trimmed ** 2, axis=1))
    else:
        frame_rms = np.array([rms])
    nonsilent = frame_rms >= 10 ** (-45.0 / 20.0)
    silence_ratio = float(1.0 - np.mean(nonsilent))
    voiced_seconds = float(np.sum(nonsilent) * frame / sr)
    warnings = []
    if duration < 2.0:
        warnings.append("reference is shorter than 2s; zero-shot timbre may be unstable")
    elif duration > 30.0:
        warnings.append("reference is longer than 30s; trim to the cleanest phrase for faster and more predictable zero-shot prompting")
    if voiced_seconds < 1.0 or silence_ratio > 0.75:
        warnings.append("reference is mostly silence or contains too little usable voiced material")
    if peak >= 0.999 or clipping_ratio > 0.001:
        warnings.append("reference appears clipped; use a cleaner non-distorted vocal take")
    if rms_dbfs < -45.0:
        warnings.append("reference level is very low; increase input gain without clipping")
    if sample_rate < 16000:
        warnings.append("sample rate is below 16kHz; use a cleaner vocal recording")
    pitch_range = _estimate_vocal_pitch_range(mono, sr)
    return {
        "peak_level": round(peak, 5),
        "clipping_ratio": round(clipping_ratio, 6),
        "rms_dbfs": round(float(rms_dbfs), 2),
        "silence_ratio": round(silence_ratio, 4),
        "voiced_seconds": round(voiced_seconds, 3),
        "quality_warnings": warnings,
        **pitch_range,
    }

_ROOT_LOCK_GUARD = threading.Lock()
_ROOT_LOCKS: dict[Path, threading.RLock] = {}
_THREAD_LOCK_STATE = threading.local()


def _thread_lock_for_root(root: Path) -> threading.RLock:
    resolved = Path(root).resolve(strict=False)
    with _ROOT_LOCK_GUARD:
        lock = _ROOT_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _ROOT_LOCKS[resolved] = lock
        return lock


@contextmanager
def _lock_for_root(root: Path) -> Iterator[None]:
    resolved = Path(root).resolve(strict=False)
    lock = _thread_lock_for_root(resolved)
    depths: dict[Path, int] | None = getattr(_THREAD_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _THREAD_LOCK_STATE.depths = depths
    with lock:
        depth = depths.get(resolved, 0)
        if depth == 0:
            with exclusive_file_lock(resolved / ".voice_library.lock"):
                depths[resolved] = 1
                try:
                    yield
                finally:
                    depths.pop(resolved, None)
        else:
            depths[resolved] = depth + 1
            try:
                yield
            finally:
                depths[resolved] = depth


class VoiceLibrary:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.metadata_path = self.root / "voices.json"
        self._lock_root = self.root
        self._lock = _thread_lock_for_root(self.root)

    def _load(self) -> builtins.list[VoiceProfile]:
        with _lock_for_root(self._lock_root):
            if not self.metadata_path.exists():
                return []
            try:
                payload = json.loads(read_text_shared(self.metadata_path, encoding="utf-8"))
                if not isinstance(payload, list):
                    raise ValueError("voice library metadata must be a JSON list")
                return [VoiceProfile.model_validate(item) for item in payload]
            except Exception as exc:
                raise ValueError("voice library metadata voices.json is corrupt or unreadable") from exc

    def _save(self, voices: builtins.list[VoiceProfile]) -> None:
        with _lock_for_root(self._lock_root):
            payload = json.dumps([voice.model_dump(mode="json") for voice in voices], ensure_ascii=False, indent=2)
            atomic_write_text(self.metadata_path, payload)

    def _backfill_missing_pitch_ranges(self, voices: builtins.list[VoiceProfile]) -> builtins.list[VoiceProfile]:
        changed = False
        updated: builtins.list[VoiceProfile] = []
        for voice in voices:
            if voice.pitch_median_midi is None and voice.voiced_seconds >= 0.25 and Path(voice.path).exists():
                try:
                    check_audio_file_budget(Path(voice.path))
                    data, sr = sf.read(str(voice.path), always_2d=True, dtype="float32")
                    mono = data.mean(axis=1, dtype=np.float64)
                    pitch_info = _estimate_vocal_pitch_range(mono, int(sr))
                    if pitch_info["pitch_median_midi"] is not None:
                        voice = voice.model_copy(update=pitch_info)
                        changed = True
                except Exception:
                    pass
            updated.append(voice)
        if changed:
            try:
                self._save(updated)
            except Exception:
                pass
        return updated

    def list(self) -> builtins.list[VoiceProfile]:
        with _lock_for_root(self._lock_root):
            loaded = self._backfill_missing_pitch_ranges(self._load())
            customs = sorted(
                [voice for voice in loaded if Path(voice.path).exists()],
                key=lambda voice: voice.created_at,
                reverse=True,
            )
            return customs + list(premade_voice_profiles())

    def get(self, voice_id: str) -> VoiceProfile:
        with _lock_for_root(self._lock_root):
            loaded = self._load()
            for voice in loaded:
                if voice.id == voice_id:
                    if voice.pitch_median_midi is None and voice.voiced_seconds >= 0.25 and Path(voice.path).exists():
                        refreshed = self._backfill_missing_pitch_ranges(loaded)
                        for item in refreshed:
                            if item.id == voice_id:
                                return item
                    return voice
        for voice in premade_voice_profiles():
            if voice.id == voice_id:
                return voice
        raise KeyError(f"voice not found: {voice_id}")

    @staticmethod
    def is_premade_voice(voice: VoiceProfile) -> bool:
        """Whether a profile is an immutable bundled open demo reference."""
        return voice.origin == PREMADE_VOICE_SOURCE

    def audio_path_allowed(self, voice: VoiceProfile, path: Path) -> bool:
        """Validate that a served voice path is inside the mutable root or a bundled demo."""
        resolved = path.resolve()
        root = self.root.resolve()
        if root in resolved.parents:
            return True
        return self.is_premade_voice(voice) and resolved in premade_voice_paths()

    def create(self, filename: str, stream: BinaryIO) -> VoiceProfile:
        from bdf_studio.core.platform_utils import atomic_replace

        max_upload_bytes = 100 * 1024 * 1024
        original = sanitize_filename_component(filename or "reference.wav", fallback="reference.wav", preserve_spaces=True)
        suffix = Path(original).suffix.lower() or ".wav"
        if suffix not in AUDIO_SUFFIXES:
            raise ValueError(f"unsupported reference voice format: {suffix}")
        voice_id = new_id("voice")
        safe_stem = sanitize_filename_component(Path(original).stem, fallback="reference")
        destination = self.root / f"{voice_id}_{safe_stem}{suffix}"
        temporary = self.root / f".{voice_id}_{safe_stem}.tmp{suffix}"
        try:
            written = 0
            with temporary.open("wb") as handle:
                while True:
                    chunk = stream.read(1024 * 256)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_upload_bytes:
                        raise ValueError("reference voice upload exceeds 100 MiB size limit")
                    handle.write(chunk)
            try:
                info = sf.info(str(temporary))
                duration = info.frames / float(info.samplerate)
                sample_rate = int(info.samplerate)
                channels = int(info.channels)
            except Exception as exc:
                raise ValueError("reference voice is not readable audio") from exc
            if duration <= 0.05:
                raise ValueError("reference voice is too short")
            quality = analyze_voice_quality(temporary, duration, sample_rate, strict_decode=True)
            atomic_replace(temporary, destination)
            voice = VoiceProfile(
                id=voice_id,
                name=Path(original).stem or "Reference voice",
                path=str(destination),
                created_at=time.time(),
                duration_seconds=round(duration, 3),
                sample_rate=sample_rate,
                channels=channels,
                size_bytes=destination.stat().st_size,
                **quality,
            )
            with _lock_for_root(self._lock_root):
                voices = self._load()
                voices.append(voice)
                self._save(voices)
            return voice
        except BaseException:
            temporary.unlink(missing_ok=True)
            destination.unlink(missing_ok=True)
            raise


    def create_trimmed_copy(self, voice_id: str, start_seconds: float, end_seconds: float) -> VoiceProfile:
        start_seconds = float(start_seconds)
        end_seconds = float(end_seconds)
        if not math.isfinite(start_seconds) or not math.isfinite(end_seconds):
            raise ValueError("trim requires finite start and end times")
        source_voice = self.get(voice_id)
        if start_seconds < 0 or end_seconds <= start_seconds:
            raise ValueError("trim requires 0 <= start < end")
        if end_seconds - start_seconds <= 0.05:
            raise ValueError("trimmed reference voice is too short")
        if end_seconds > source_voice.duration_seconds + 0.02:
            raise ValueError("trim end exceeds reference duration")
        source_path = Path(source_voice.path).resolve()
        root = self.root.resolve()
        allowed_external = self.is_premade_voice(source_voice) and source_path in premade_voice_paths()
        if (root not in source_path.parents and not allowed_external) or not source_path.exists():
            raise ValueError("reference voice audio not found")
        check_audio_file_budget(source_path)
        try:
            data, sample_rate = sf.read(str(source_path), always_2d=True, dtype="float32")
        except Exception as exc:
            raise ValueError("reference voice is not readable audio") from exc
        start_frame = int(round(start_seconds * sample_rate))
        end_frame = min(len(data), int(round(end_seconds * sample_rate)))
        if end_frame <= start_frame:
            raise ValueError("trim range contains no audio")
        trimmed = data[start_frame:end_frame]
        new_voice_id = new_id("voice")
        safe_stem = sanitize_filename_component(source_voice.name, fallback="reference")
        destination = self.root / f"{new_voice_id}_{safe_stem}_trim.wav"
        try:
            sf.write(str(destination), trimmed, sample_rate, format="WAV", subtype="PCM_16")
            duration = len(trimmed) / float(sample_rate)
            channels = int(trimmed.shape[1]) if trimmed.ndim == 2 else 1
            quality = analyze_voice_quality(destination, duration, sample_rate)
            voice = VoiceProfile(
                id=new_voice_id,
                name=f"{source_voice.name} trimmed",
                path=str(destination),
                created_at=time.time(),
                duration_seconds=round(duration, 3),
                sample_rate=int(sample_rate),
                channels=channels,
                size_bytes=destination.stat().st_size,
                source_voice_id=source_voice.id,
                trim_start_seconds=round(float(start_seconds), 3),
                trim_end_seconds=round(float(end_seconds), 3),
                native_language=source_voice.native_language,
                tags=list(source_voice.tags),
                license_label=source_voice.license_label,
                **quality,
            )
            with _lock_for_root(self._lock_root):
                voices = self._load()
                voices.append(voice)
                self._save(voices)
            return voice
        except BaseException:
            destination.unlink(missing_ok=True)
            raise

    def rename(self, voice_id: str, name: str) -> VoiceProfile:
        if any(voice.id == voice_id for voice in premade_voice_profiles()):
            raise ValueError("built-in open demo voices cannot be renamed; create a trimmed custom copy instead")
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("voice name must not be empty")
        with _lock_for_root(self._lock_root):
            voices = self._load()
            for index, voice in enumerate(voices):
                if voice.id == voice_id:
                    updated = voice.model_copy(update={"name": cleaned})
                    voices[index] = updated
                    self._save(voices)
                    return updated
        raise KeyError(f"voice not found: {voice_id}")

    def delete(self, voice_id: str) -> VoiceProfile:
        if any(voice.id == voice_id for voice in premade_voice_profiles()):
            raise ValueError("built-in open demo voices cannot be deleted; assign a different voice or create a trimmed custom copy")
        with _lock_for_root(self._lock_root):
            voices = self._load()
            for index, voice in enumerate(voices):
                if voice.id == voice_id:
                    voices.pop(index)
                    self._save(voices)
                    if voice.path:
                        target_file = Path(voice.path).resolve(strict=False)
                        allowed_root = self.root.resolve(strict=False)
                        if target_file != allowed_root and target_file.is_relative_to(allowed_root):
                            target_file.unlink(missing_ok=True)
                    return voice
        raise KeyError(f"voice not found: {voice_id}")


    @property
    def library_state_path(self) -> Path:
        return self.root / "voice_library_state.json"

    def _library_voice_ids(self) -> set[str]:
        return {voice.id for voice in self.list()}

    def load_library_state(self) -> dict:
        """Load persistent local voice likes/recents, pruning references to deleted voices."""
        with _lock_for_root(self._lock_root):
            valid_ids = self._library_voice_ids()
            state = {"likes": [], "recent": []}
            if self.library_state_path.exists():
                try:
                    raw = json.loads(read_text_shared(self.library_state_path, encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ValueError(f"voice library state is unreadable or corrupt: {self.library_state_path.name}") from exc
                if not isinstance(raw, dict):
                    raise ValueError(f"voice library state is corrupt: expected an object in {self.library_state_path.name}")
                state = raw
            likes = []
            for item in state.get("likes", []) if isinstance(state.get("likes", []), list) else []:
                voice_id = str(item)
                if voice_id in valid_ids and voice_id not in likes:
                    likes.append(voice_id)
            recent = []
            for item in state.get("recent", []) if isinstance(state.get("recent", []), list) else []:
                if not isinstance(item, dict):
                    continue
                voice_id = str(item.get("voice_id") or item.get("id") or "")
                if voice_id not in valid_ids or any(entry["voice_id"] == voice_id for entry in recent):
                    continue
                try:
                    at = float(item.get("at", 0.0))
                except Exception:
                    at = 0.0
                recent.append({"voice_id": voice_id, "at": at})
            recent.sort(key=lambda item: item["at"], reverse=True)
            return {"likes": likes[:128], "recent": recent[:24]}

    def _save_library_state(self, state: dict) -> None:
        with _lock_for_root(self._lock_root):
            atomic_write_text(self.library_state_path, json.dumps(state, ensure_ascii=False, indent=2))

    def set_voice_like(self, voice_id: str, liked: bool) -> dict:
        """Persist whether an existing custom or premade voice is liked."""
        with _lock_for_root(self._lock_root):
            self.get(voice_id)
            state = self.load_library_state()
            likes = [item for item in state["likes"] if item != voice_id]
            if liked:
                likes.append(voice_id)
            state["likes"] = likes[:128]
            self._save_library_state(state)
            return state

    def record_voice_use(self, voice_id: str) -> dict:
        """Record a real assignment/placement use for local Recent ordering."""
        with _lock_for_root(self._lock_root):
            self.get(voice_id)
            state = self.load_library_state()
            entry = {"voice_id": voice_id, "at": time.time()}
            state["recent"] = [entry] + [item for item in state["recent"] if item.get("voice_id") != voice_id]
            state["recent"] = state["recent"][:12]
            self._save_library_state(state)
            return state

    def library_payload(self) -> dict:
        """Return voices plus truthful local-only library state for API/CLI/MCP clients."""
        with _lock_for_root(self._lock_root):
            state = self.load_library_state()
            return {
                "voices": [voice.model_dump(mode="json") for voice in self.list()],
                "likes": state["likes"],
                "recent": state["recent"],
                "path": str(self.root),
                "truth": "Local BDF Studio voice-library state only. Likes/Recent are local usage metadata; ACE proprietary singer catalogs, cloud accounts, license management, and unavailable singer attributes are not faked.",
            }

    @property
    def unison_presets_path(self) -> Path:
        return self.root / "unison_presets.json"

    def _load_unison_presets(self) -> builtins.list[UnisonPreset]:
        with _lock_for_root(self._lock_root):
            if not self.unison_presets_path.exists():
                return []
            try:
                payload = json.loads(read_text_shared(self.unison_presets_path, encoding="utf-8"))
                if not isinstance(payload, list):
                    raise ValueError("unison preset metadata must be a JSON list")
                return [UnisonPreset.model_validate(item) for item in payload]
            except Exception as exc:
                raise ValueError("unison preset metadata unison_presets.json is corrupt or unreadable") from exc

    def _save_unison_presets(self, presets: builtins.list[UnisonPreset]) -> None:
        with _lock_for_root(self._lock_root):
            payload = json.dumps([preset.model_dump(mode="json") for preset in presets], ensure_ascii=False, indent=2)
            atomic_write_text(self.unison_presets_path, payload)

    def list_unison_presets(self) -> builtins.list[UnisonPreset]:
        with _lock_for_root(self._lock_root):
            return sorted(self._load_unison_presets(), key=lambda preset: preset.updated_at, reverse=True)

    def get_unison_preset(self, preset_id: str) -> UnisonPreset:
        with _lock_for_root(self._lock_root):
            for preset in self._load_unison_presets():
                if preset.id == preset_id:
                    return preset
        raise KeyError(f"unison preset not found: {preset_id}")

    def save_unison_preset(self, name: str, tags: builtins.list[str] | None, language: str, offset_ms: float, spread: float, voices: builtins.list[dict]) -> UnisonPreset:
        fields = validate_unison_preset_fields(name, tags, language, offset_ms, spread, voices)
        now = time.time()
        preset = UnisonPreset(id=new_id("unisonpreset"), created_at=now, updated_at=now, **fields)
        with _lock_for_root(self._lock_root):
            presets = self._load_unison_presets()
            presets.append(preset)
            self._save_unison_presets(presets)
            return preset

    def update_unison_preset(self, preset_id: str, name: str | None = None, tags: builtins.list[str] | None = None, language: str | None = None) -> UnisonPreset:
        with _lock_for_root(self._lock_root):
            presets = self._load_unison_presets()
            for index, preset in enumerate(presets):
                if preset.id != preset_id:
                    continue
                updated = preset.model_copy(update={
                    "name": preset.name if name is None else name,
                    "tags": preset.tags if tags is None else tags,
                    "language": preset.language if language is None else language,
                    "updated_at": time.time(),
                })
                fields = validate_unison_preset_fields(updated.name, updated.tags, updated.language, updated.offset_ms, updated.spread, [voice.model_dump(mode="json") for voice in updated.voices])
                updated = updated.model_copy(update=fields)
                presets[index] = updated
                self._save_unison_presets(presets)
                return updated
        raise KeyError(f"unison preset not found: {preset_id}")

    def delete_unison_preset(self, preset_id: str) -> UnisonPreset:
        with _lock_for_root(self._lock_root):
            presets = self._load_unison_presets()
            for index, preset in enumerate(presets):
                if preset.id == preset_id:
                    presets.pop(index)
                    self._save_unison_presets(presets)
                    return preset
        raise KeyError(f"unison preset not found: {preset_id}")
