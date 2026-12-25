from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
import unicodedata
import uuid
import zipfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator, Sequence

import numpy as np
import soundfile as sf

from bdf_studio.core.audio import (
    downmix_to_stereo,
    mix_tracks,
    read_audio,
    resample_linear,
    true_peak_db,
    write_wav,
)
from bdf_studio.core.chords import render_chord_track_audio
from bdf_studio.core.crossfade import apply_automatic_crossfades
from bdf_studio.core.effects import apply_effect_chain, apply_master_limiter, apply_room_effect
from bdf_studio.core.expression import _seconds_to_ticks_array
from bdf_studio.core.freeze import frozen_track_is_fresh, resolve_media_path
from bdf_studio.core.karaoke_style import KARAOKE_SCENE_TEMPLATE_IDS
from bdf_studio.core.midi_clips import control_value_at, midi_crossfade_intervals
from bdf_studio.core.models import (
    AudioClip,
    EffectInstance,
    EnvelopePoint,
    LimiterSettings,
    Project,
    project_master_volume,
)
from bdf_studio.core.platform_utils import (
    atomic_replace,
    default_karaoke_font_family,
    ffmpeg_filter_path,
    ffmpeg_install_hint,
    sanitize_filename_component,
    subprocess_no_window_kwargs,
)
from bdf_studio.core.routing import (
    MASTER_OUTPUT_TARGET,
    active_sends,
    bus_topology,
    output_target,
    project_uses_bus_routing,
    validate_project_routing,
)
from bdf_studio.core.vocal_rendering import (
    independent_vocal_clip_render_sources,
    independent_vocal_mix_audio,
    position_vocal_clip_audio,
)


_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]{1,15}:")
_ALLOWED_EXPORT_MEDIA_ROOTS: ContextVar[tuple[Path, ...] | None] = ContextVar(
    "bdf_studio_export_allowed_media_roots",
    default=None,
)


def _normalize_allowed_roots(roots: Sequence[Path] | None) -> tuple[Path, ...] | None:
    if roots is None:
        return None
    resolved: list[Path] = []
    for root in roots:
        try:
            resolved.append(Path(root).expanduser().resolve())
        except OSError:
            continue
    return tuple(resolved)


@contextmanager
def export_media_root_fence(roots: Sequence[Path]) -> Iterator[None]:
    token = _ALLOWED_EXPORT_MEDIA_ROOTS.set(_normalize_allowed_roots(roots))
    try:
        yield
    finally:
        _ALLOWED_EXPORT_MEDIA_ROOTS.reset(token)


def _resolve(path_value: str, *, allowed_roots: Sequence[Path] | None = None) -> Path:
    raw = str(path_value or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("media path is empty or contains invalid null characters")
    if _URI_SCHEME_RE.match(raw) and not (len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("\\", "/")):
        raise ValueError(f"unsupported URI scheme in media path: {raw.split(':', 1)[0]}")
    path = Path(raw)
    resolved = (path if path.is_absolute() else Path.cwd() / path).resolve()
    roots = _normalize_allowed_roots(allowed_roots) if allowed_roots is not None else _ALLOWED_EXPORT_MEDIA_ROOTS.get()
    if roots is not None:
        if not any(resolved == root or resolved.is_relative_to(root) for root in roots):
            raise ValueError("media path is outside allowed workspace data directories")
    return resolved



def _apply_clip_fades(data: np.ndarray, project: Project, clip: AudioClip, sample_rate: int) -> np.ndarray:
    """Apply linear clip edge fades in the exported source slice."""
    if not len(data):
        return data
    processed = np.array(data, dtype=np.float32, copy=True)
    half = len(processed) // 2
    fade_in_seconds = project.tick_duration_seconds(clip.start_ticks, max(0, clip.fade_in_ticks))
    if clip.duration_ticks is not None:
        end_ticks = clip.start_ticks + clip.duration_ticks
        fade_out_seconds = project.tick_duration_seconds(end_ticks - max(0, clip.fade_out_ticks), max(0, clip.fade_out_ticks))
    else:
        fade_out_seconds = project.tick_duration_seconds(clip.start_ticks, max(0, clip.fade_out_ticks))
    fade_in = min(half, int(round(fade_in_seconds * sample_rate)))
    fade_out = min(half, int(round(fade_out_seconds * sample_rate)))
    if fade_in > 1:
        processed[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)[:, None]
    if fade_out > 1:
        processed[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)[:, None]
    return processed



LOUDNESS_TARGET_LUFS = -14.0
# Export slightly below the user-facing -1 dBTP ceiling so codec/quantization
# rounding cannot produce an exactly-at-ceiling master.
LOUDNESS_TRUE_PEAK_TARGET_DBTP = -1.1
LOUDNESS_TRUE_PEAK_SAFE_MARGIN_DBTP = -1.05
LOUDNESS_LRA_TARGET = 11.0


def _enforce_true_peak_ceiling(path: Path, sample_rate: int, ceiling_dbtp: float = LOUDNESS_TRUE_PEAK_SAFE_MARGIN_DBTP) -> bool:
    """Verify rendered WAV with 4x oversampling (including boundary reflection) and trim if above ceiling."""
    try:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception as exc:
        raise RuntimeError(f"master output validation failed: {exc}") from exc
    if not len(data):
        return False
    measured = true_peak_db(data, sr, oversample=4)
    if not math.isfinite(measured) or measured <= ceiling_dbtp:
        return False
    scale = 10.0 ** ((ceiling_dbtp - measured - 0.01) / 20.0)
    trimmed = np.asarray(data.astype(np.float64) * scale, dtype=np.float32)
    staged = path.with_name(f".{path.stem}.{uuid.uuid4().hex[:8]}.tp.wav")
    try:
        write_wav(staged, trimmed, sr or sample_rate, normalize=False)
        atomic_replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
    return True


def _ffmpeg_loudness_measurement(path: Path) -> dict[str, float]:
    """Measure integrated loudness/true peak through ffmpeg's EBU R128 loudnorm filter."""
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-protocol_whitelist", "file,pipe", "-i", str(path),
        "-af", f"loudnorm=I={LOUDNESS_TARGET_LUFS}:TP={LOUDNESS_TRUE_PEAK_TARGET_DBTP}:LRA={LOUDNESS_LRA_TARGET}:print_format=json", "-f", "null", "-",
    ]
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, **subprocess_no_window_kwargs())
    except FileNotFoundError as exc:
        raise RuntimeError(f"ffmpeg is required for standards-compliant -14 LUFS/-1 dBTP master export ({ffmpeg_install_hint()})") from exc
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"ffmpeg loudness measurement failed: {exc.stderr[-500:]}") from exc
    match = re.search(r'\{\s*"input_i"\s*:.*?\}', result.stderr, re.S)
    if not match:
        raise RuntimeError("ffmpeg loudness measurement did not emit machine-readable statistics")
    raw = json.loads(match.group(0))
    return {
        "input_i": float(raw["input_i"]),
        "input_tp": float(raw["input_tp"]),
        "input_lra": float(raw["input_lra"]),
        "input_thresh": float(raw["input_thresh"]),
        "target_offset": float(raw.get("target_offset", 0.0)),
    }


def _measurement_is_compliant(measurement: dict[str, float]) -> bool:
    return (
        abs(measurement["input_i"] - LOUDNESS_TARGET_LUFS) <= 0.3
        and measurement["input_tp"] < -1.0
    )


def _write_linear_master(input_path: Path, samples: np.ndarray, output_path: Path, sample_rate: int) -> dict[str, float]:
    """Apply transparent constant-gain loudness normalization when peak headroom permits."""
    measured = _ffmpeg_loudness_measurement(input_path)
    if not all(np.isfinite(value) for value in measured.values()):
        raise RuntimeError("cannot loudness-normalize a silent or invalid master")
    gain_db = LOUDNESS_TARGET_LUFS - measured["input_i"]
    if measured["input_tp"] + gain_db > LOUDNESS_TRUE_PEAK_TARGET_DBTP:
        gain_db = LOUDNESS_TRUE_PEAK_TARGET_DBTP - measured["input_tp"]
    write_wav(output_path, samples * (10.0 ** (gain_db / 20.0)), sample_rate, normalize=False)
    _enforce_true_peak_ceiling(output_path, sample_rate)
    return _ffmpeg_loudness_measurement(output_path)


def _run_two_pass_loudnorm(input_path: Path, output_path: Path, sample_rate: int) -> dict[str, float]:
    measured = _ffmpeg_loudness_measurement(input_path)
    if not all(np.isfinite(value) for value in measured.values()):
        raise RuntimeError("cannot loudness-normalize a silent or invalid master")
    loudnorm = (
        f"loudnorm=I={LOUDNESS_TARGET_LUFS}:TP={LOUDNESS_TRUE_PEAK_TARGET_DBTP}:LRA={LOUDNESS_LRA_TARGET}:"
        f"measured_I={measured['input_i']}:measured_TP={measured['input_tp']}:"
        f"measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}:"
        f"offset={measured['target_offset']}:linear=true"
    )
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-y", "-protocol_whitelist", "file,pipe", "-i", str(input_path),
        "-af", loudnorm, "-ar", str(sample_rate), "-c:a", "pcm_s24le", str(output_path),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, **subprocess_no_window_kwargs())
    except FileNotFoundError as exc:
        raise RuntimeError(f"ffmpeg is required for standards-compliant -14 LUFS/-1 dBTP master export ({ffmpeg_install_hint()})") from exc
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"ffmpeg loudness normalization failed: {exc.stderr[-700:]}") from exc
    _enforce_true_peak_ceiling(output_path, sample_rate)
    output = _ffmpeg_loudness_measurement(output_path)
    if not _measurement_is_compliant(output):
        raise RuntimeError(
            "ffmpeg loudness normalization validation failed: "
            f"{output['input_i']:.2f} LUFS, {output['input_tp']:.2f} dBTP"
        )
    return output


def _run_adaptive_peak_limited_master(input_path: Path, output_path: Path, sample_rate: int) -> dict[str, float]:
    """Master peaky material with iterative constant gain plus a 4x true-peak safety limiter.

    ffmpeg loudnorm's linear mode cannot always satisfy both integrated loudness and
    true-peak ceilings for high-crest-factor material. This fallback limits at 4x
    oversampling, performs a final 4x oversampled true-peak ceiling verification and
    trim to <= -1.05 dBTP, and accepts peak-saturated impulse material cleanly once
    the true-peak ceiling is guaranteed.
    """
    measured = _ffmpeg_loudness_measurement(input_path)
    if not all(np.isfinite(value) for value in measured.values()):
        raise RuntimeError("cannot loudness-normalize a silent or invalid master")
    gain_db = min(24.0, LOUDNESS_TARGET_LUFS - measured["input_i"] + measured.get("target_offset", 0.0))
    limit_linear = 0.85
    oversample_rate = max(48000, int(sample_rate)) * 4
    last_measurement: dict[str, float] | None = None
    prev_loudness: float | None = None
    for _ in range(5):
        chain = (
            f"volume={gain_db:.6f}dB,"
            f"aresample={oversample_rate}:resampler=soxr:precision=20,"
            f"alimiter=limit={limit_linear}:level=false,"
            f"aresample={sample_rate}:resampler=soxr:precision=20"
        )
        cmd = [
            "ffmpeg", "-hide_banner", "-nostdin", "-y", "-protocol_whitelist", "file,pipe", "-i", str(input_path),
            "-af", chain, "-ar", str(sample_rate), "-c:a", "pcm_s24le", str(output_path),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, **subprocess_no_window_kwargs())
        except FileNotFoundError as exc:
            raise RuntimeError(f"ffmpeg is required for standards-compliant -14 LUFS/-1 dBTP master export ({ffmpeg_install_hint()})") from exc
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            # Fallback without soxr if ffmpeg build omits libsoxr
            fallback_chain = (
                f"volume={gain_db:.6f}dB,"
                f"aresample={oversample_rate},"
                f"alimiter=limit={limit_linear}:level=false,"
                f"aresample={sample_rate}"
            )
            fallback_cmd = [
                "ffmpeg", "-hide_banner", "-nostdin", "-y", "-protocol_whitelist", "file,pipe", "-i", str(input_path),
                "-af", fallback_chain, "-ar", str(sample_rate), "-c:a", "pcm_s24le", str(output_path),
            ]
            try:
                subprocess.run(fallback_cmd, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, **subprocess_no_window_kwargs())
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc2:
                raise RuntimeError(f"ffmpeg adaptive peak-limited mastering failed: {getattr(exc2, 'stderr', '')[-700:]}") from exc
        _enforce_true_peak_ceiling(output_path, sample_rate, ceiling_dbtp=LOUDNESS_TRUE_PEAK_SAFE_MARGIN_DBTP)
        last_measurement = _ffmpeg_loudness_measurement(output_path)
        if last_measurement["input_tp"] > -1.0:
            _enforce_true_peak_ceiling(
                output_path,
                sample_rate,
                ceiling_dbtp=LOUDNESS_TRUE_PEAK_SAFE_MARGIN_DBTP - (last_measurement["input_tp"] - (-1.05)),
            )
            last_measurement = _ffmpeg_loudness_measurement(output_path)
        if _measurement_is_compliant(last_measurement):
            return last_measurement
        if prev_loudness is not None and abs(last_measurement["input_i"] - prev_loudness) < 0.25 and last_measurement["input_tp"] < -1.0:
            # High-crest-factor material saturated against the true-peak limiter ceiling.
            return last_measurement
        prev_loudness = last_measurement["input_i"]
        gain_db = min(24.0, gain_db + (LOUDNESS_TARGET_LUFS - last_measurement["input_i"]))
    assert last_measurement is not None
    if last_measurement["input_tp"] <= -1.0 and math.isfinite(last_measurement["input_i"]):
        return last_measurement
    raise RuntimeError(
        "ffmpeg adaptive peak-limited mastering validation failed: "
        f"{last_measurement['input_i']:.2f} LUFS, {last_measurement['input_tp']:.2f} dBTP"
    )


def write_standards_compliant_master(samples: np.ndarray, output_path: Path, sample_rate: int) -> Path:
    """Write a master whose loudness is validated with ffmpeg rather than approximation."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bdf-studio-premaster-", dir=output_path.parent) as tmp_dir:
        work_dir = Path(tmp_dir)
        temporary = work_dir / "premaster.wav"
        candidate = work_dir / "candidate.wav"
        if not len(samples) or float(np.max(np.abs(samples))) < 1e-8:
            write_wav(candidate, samples, sample_rate, normalize=False)
            atomic_replace(candidate, output_path)
            return output_path
        write_wav(temporary, samples, sample_rate, normalize=False, subtype="FLOAT")
        linear_measurement = _write_linear_master(temporary, samples, candidate, sample_rate)
        if _measurement_is_compliant(linear_measurement):
            atomic_replace(candidate, output_path)
            return output_path
        try:
            _run_two_pass_loudnorm(temporary, candidate, sample_rate)
        except RuntimeError as loudnorm_error:
            try:
                _run_adaptive_peak_limited_master(temporary, candidate, sample_rate)
            except RuntimeError as adaptive_error:
                raise loudnorm_error from adaptive_error
        atomic_replace(candidate, output_path)
    return output_path



def _embedded_video_has_source(project: Project) -> bool:
    state = project.video_track
    clip = state.clip
    if clip is None or not clip.has_audio or clip.audio_detached or state.mute or not clip.path:
        return False
    return _resolve(clip.path).exists()


def _track_uses_track_render_path(track) -> bool:
    """Whether track-level render_path participates in export mixdown.

    Clip-based Audio/Accompaniment tracks store editable arrangement AudioClips in
    track.clips and must not fall back to stale track.render_path when clips are
    deleted, processed, warped, or consolidated.
    """
    if not getattr(track, "render_path", None):
        return False
    track_type = getattr(getattr(track, "type", None), "value", getattr(track, "type", None))
    return track_type not in {"audio", "accompaniment"}


def _track_has_audible_source(project: Project, track) -> bool:
    if track.mute:
        return False
    if frozen_track_is_fresh(project, track):
        state = track.frozen
        if state is not None and _resolve(state.audio_path).exists():
            return True
    if getattr(track, "type", None) is not None and track.type.value == "midi":
        if any(not clip.disabled and bool(clip.notes) for clip in track.midi_clips or []):
            return True
    if _independent_vocal_clip_sources(project, track) is not None:
        return True
    if track.type == "vocal" and independent_vocal_mix_audio(project, track) is not None:
        return True
    if _track_uses_track_render_path(track) and _resolve(track.render_path).exists():
        return True
    frozen_clip_id = track.frozen.audio_clip_id if getattr(track, "frozen", None) is not None else None
    for clip in track.clips:
        if clip.disabled or clip.id == frozen_clip_id:
            continue
        if clip.duration_ticks is not None and int(clip.duration_ticks) <= 0:
            continue
        if _resolve(clip.path).exists():
            return True
    return False


def _any_active_solo(project: Project) -> bool:
    if _embedded_video_has_source(project) and project.video_track.solo:
        return True
    return any(track.solo and _track_has_audible_source(project, track) for track in project.tracks)


def audible_tracks(project: Project):
    """Tracks audible in the current mixer state under standard solo/mute semantics."""
    soloed = _any_active_solo(project)
    return [track for track in project.tracks if not track.mute and (not soloed or track.solo)]


def embedded_video_audio_audible(project: Project) -> bool:
    """Whether the Video Track's embedded audio participates in the project mix."""
    if not _embedded_video_has_source(project):
        return False
    soloed = _any_active_solo(project)
    return not soloed or bool(project.video_track.solo)


def _decode_embedded_video_audio(path: Path, sample_rate: int) -> np.ndarray:
    """Decode video-embedded audio through ffmpeg because soundfile cannot read MP4/MOV."""
    with tempfile.TemporaryDirectory(prefix="bdf-studio-video-audio-") as temporary:
        wav = Path(temporary) / "embedded.wav"
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file,pipe", "-i", str(path), "-vn", "-ac", "2", "-ar", str(sample_rate),
            "-c:a", "pcm_s16le", str(wav),
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, **subprocess_no_window_kwargs())
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"ffmpeg embedded-video audio decode failed: {exc}") from exc
        if result.returncode != 0 or not wav.exists():
            raise RuntimeError(f"ffmpeg embedded-video audio decode failed: {(result.stderr or result.stdout)[-500:]}")
        data, _ = read_audio(wav)
        return data


def _embedded_video_audio_buffer(project: Project, sample_rate: int) -> tuple[np.ndarray, int] | None:
    """Decode and position embedded video audio with the same audible state as transport."""
    if not embedded_video_audio_audible(project):
        return None
    state = project.video_track
    clip = state.clip
    if clip is None:
        return None
    path = _resolve(clip.path)
    if not path.exists():
        return None
    data = _decode_embedded_video_audio(path, sample_rate)
    if data.ndim == 1:
        data = data[:, None]
    duration_seconds = project.tick_duration_seconds(clip.start_ticks, clip.duration_ticks)
    source_offset_seconds = (
        project.seconds_between_ticks(clip.start_ticks - int(clip.offset_ticks), clip.start_ticks)
        if clip.offset_ticks
        else 0.0
    )
    source_start = max(0, int(round(source_offset_seconds * sample_rate)))
    source_end = source_start + max(0, int(round(duration_seconds * sample_rate)))
    data = data[source_start:source_end]
    if not len(data):
        return None
    proxy = AudioClip(
        path=str(path),
        start_ticks=clip.start_ticks,
        duration_ticks=clip.duration_ticks,
        fade_in_ticks=clip.fade_in_ticks,
        fade_out_ticks=clip.fade_out_ticks,
        gain_db=clip.gain_db,
    )
    data = _apply_clip_fades(data, project, proxy, sample_rate)
    timeline_offset = int(round(project.ticks_to_seconds(clip.start_ticks) * sample_rate))
    if timeline_offset:
        padding = np.zeros((timeline_offset, data.shape[1]), dtype=data.dtype)
        data = np.concatenate([padding, data], axis=0)
    gain = (10.0 ** (clip.gain_db / 20.0)) * state.volume
    return data * gain, sample_rate



def _apply_stereo_panner(data: np.ndarray, pan_value: float) -> np.ndarray:
    """Apply the WebAudio StereoPannerNode algorithm to mono or stereo samples."""
    if not len(data):
        return data
    pan = max(-1.0, min(1.0, float(pan_value)))
    mono = data.ndim == 1 or data.shape[1] == 1
    x = (pan + 1.0) / 2.0 if mono else (pan + 1.0 if pan <= 0.0 else pan)
    gain_left = math.cos(x * math.pi / 2.0)
    gain_right = math.sin(x * math.pi / 2.0)
    if mono:
        source = data if data.ndim == 1 else data[:, 0]
        return np.stack([source * gain_left, source * gain_right], axis=1).astype(np.float32)
    stereo = np.array(data[:, :2], dtype=np.float32, copy=True)
    left = stereo[:, 0]
    right = stereo[:, 1]
    if pan <= 0.0:
        return np.stack([left + right * gain_left, right * gain_right], axis=1).astype(np.float32)
    return np.stack([left * gain_left, right + left * gain_right], axis=1).astype(np.float32)


def _envelope_series(project: Project, points: list[EnvelopePoint], length: int, sample_rate: int, default: float) -> np.ndarray:
    """Sample musical-tick automation at exact timeline positions for export."""
    if length <= 0:
        return np.zeros(0, dtype=np.float32)
    if not points:
        return np.full(length, default, dtype=np.float32)
    ordered = sorted(points, key=lambda point: point.ticks)
    seconds = (np.arange(length, dtype=np.float64) + 0.5) / sample_rate
    ticks = _seconds_to_ticks_array(project, seconds)
    xp = np.asarray([point.ticks for point in ordered], dtype=np.float64)
    fp = np.asarray([point.value for point in ordered], dtype=np.float64)
    return np.interp(ticks, xp, fp, left=fp[0], right=fp[-1]).astype(np.float32)


def _apply_stereo_panner_series(data: np.ndarray, pans: np.ndarray) -> np.ndarray:
    """Apply time-varying WebAudio StereoPannerNode semantics."""
    if not len(data):
        return data
    pan = np.clip(np.asarray(pans, dtype=np.float64), -1.0, 1.0)
    mono = data.ndim == 1 or data.shape[1] == 1
    if mono:
        x = (pan + 1.0) / 2.0
        gain_left = np.cos(x * math.pi / 2.0)
        gain_right = np.sin(x * math.pi / 2.0)
        source = data if data.ndim == 1 else data[:, 0]
        return np.stack([source * gain_left, source * gain_right], axis=1).astype(np.float32)
    stereo = downmix_to_stereo(data) if data.shape[1] > 2 else np.asarray(data[:, :2], dtype=np.float32)
    x = np.where(pan <= 0.0, pan + 1.0, pan)
    gain_left = np.cos(x * math.pi / 2.0)
    gain_right = np.sin(x * math.pi / 2.0)
    left = stereo[:, 0]
    right = stereo[:, 1]
    out_left = np.where(pan <= 0.0, left + right * gain_left, left * gain_left)
    out_right = np.where(pan <= 0.0, right * gain_right, right + left * gain_right)
    return np.stack([out_left, out_right], axis=1).astype(np.float32)


def _apply_track_mix(project: Project, track, data: np.ndarray, sample_rate: int) -> np.ndarray:
    """Apply static or automated track volume/pan at timeline sample positions."""
    if track.automation.volume:
        volume = _envelope_series(project, track.automation.volume, len(data), sample_rate, track.volume)
    else:
        volume = np.full(len(data), track.volume, dtype=np.float32)
    if track.automation.pan:
        pans = _envelope_series(project, track.automation.pan, len(data), sample_rate, track.pan)
    else:
        pans = np.full(len(data), track.pan, dtype=np.float32)
    panned = _apply_stereo_panner_series(data, pans)
    return panned * volume[:, None]


def _apply_midi_clip_fades(data: np.ndarray, project: Project, clip, sample_rate: int) -> np.ndarray:
    """Apply manual MIDI fades with gain clamped at the exact clip edge.

    MIDI note oscillators may carry a short synthesis tail past the visible clip end;
    a fade-out nevertheless reaches zero at the clip edge rather than at the tail end.
    """
    if not len(data) or clip.duration_ticks <= 0:
        return data
    processed = np.array(data, dtype=np.float32, copy=True)
    clip_start = clip.start_ticks
    clip_duration_seconds = project.tick_duration_seconds(clip_start, clip.duration_ticks)
    if clip_duration_seconds <= 0:
        return processed
    positions = np.minimum(np.arange(len(processed), dtype=np.float64) / sample_rate, clip_duration_seconds)
    gain = np.ones(len(processed), dtype=np.float32)
    fade_in_seconds = project.tick_duration_seconds(clip_start, clip.fade_in_ticks)
    fade_out_seconds = project.tick_duration_seconds(clip.end_ticks - clip.fade_out_ticks, clip.fade_out_ticks)
    if fade_in_seconds > 0:
        gain *= np.clip(positions / fade_in_seconds, 0.0, 1.0).astype(np.float32)
    if fade_out_seconds > 0:
        gain *= np.clip((clip_duration_seconds - positions) / fade_out_seconds, 0.0, 1.0).astype(np.float32)
    processed *= gain[:, None]
    return processed


def _apply_midi_automatic_crossfades(data: np.ndarray, project: Project, track, clip, sample_rate: int) -> np.ndarray:
    """Apply equal-power same-track overlap envelopes to one exported MIDI clip."""
    if not len(data) or clip.duration_ticks <= 0:
        return data
    intervals = midi_crossfade_intervals(track, clip)
    if not intervals:
        return data
    processed = np.array(data, dtype=np.float32, copy=True)
    clip_start = clip.start_ticks
    clip_end = clip.end_ticks
    clip_start_seconds = project.ticks_to_seconds(clip_start)
    clip_duration_seconds = project.tick_duration_seconds(clip_start, clip.duration_ticks)
    for interval in intervals:
        local_start = max(0.0, project.seconds_between_ticks(clip_start, interval.start_ticks))
        local_end = min(clip_duration_seconds, project.seconds_between_ticks(clip_start, min(interval.end_ticks, clip_end)))
        first = max(0, int(math.floor(local_start * sample_rate)))
        last = min(len(processed), int(math.ceil(local_end * sample_rate)))
        if last <= first:
            continue
        local_seconds = (first + np.arange(last - first, dtype=np.float64)) / sample_rate
        positions = _seconds_to_ticks_array(project, clip_start_seconds + local_seconds)
        progress = np.clip((positions - interval.start_ticks) / max(1e-9, interval.end_ticks - interval.start_ticks), 0.0, 1.0)
        shape = np.cos(progress * np.pi / 2.0) if interval.role == "outgoing" else np.sin(progress * np.pi / 2.0)
        processed[first:last] *= shape[:, None].astype(np.float32)
    return processed


def _midi_track_buffer(
    project: Project,
    track,
    sample_rate: int,
    apply_track_mixdown: bool = True,
    preserve_tail: bool = True,
) -> tuple[np.ndarray, int] | None:
    """Render non-source MIDI clips through FluidSynth when available.

    FluidSynth uses the installed freely redistributable GM SF2 and BDF Studio's exact
    project tempo-map timing. On hosts without FluidSynth/SF2 the deterministic
    triangle-plus-octave approximation remains as a clearly documented fallback;
    neither path is represented as ACE's proprietary piano library. Manual MIDI clip
    fades and equal-power overlap crossfades are applied per clip before summing.
    """
    if getattr(track, "type", None) is None or track.type.value != "midi":
        return None
    clip_renderings: list[tuple[float, np.ndarray]] = []
    for clip in sorted(track.midi_clips, key=lambda item: (item.start_ticks, item.id)):
        if clip.disabled:
            continue
        clip_start_seconds = project.ticks_to_seconds(clip.start_ticks)
        clip_end_seconds = project.ticks_to_seconds(clip.end_ticks)
        events = []
        for note in clip.notes:
            local_start = max(0, note.start_ticks)
            local_end = min(clip.duration_ticks, note.start_ticks + note.duration_ticks)
            if local_end <= local_start:
                continue
            absolute_start = clip.start_ticks + local_start
            absolute_end = clip.start_ticks + local_end
            start_seconds = project.ticks_to_seconds(absolute_start) - clip_start_seconds
            end_seconds = project.ticks_to_seconds(absolute_end) - clip_start_seconds
            if end_seconds <= start_seconds:
                continue
            events.append((start_seconds, end_seconds, int(note.pitch), int(note.velocity)))
        if not events:
            continue
        stereo = None
        try:
            from bdf_studio.engines.fluidsynth import FluidSynthUnavailable, render_midi_clip

            stereo = render_midi_clip(
                project,
                track,
                clip,
                sample_rate,
                tail_seconds=1.8 if preserve_tail else 0.08,
            )
        except FluidSynthUnavailable:
            stereo = None
        if stereo is not None and len(stereo):
            stereo = stereo.astype(np.float32, copy=False)
        else:
            length = max(1, int(math.ceil((clip_end_seconds - clip_start_seconds + 0.07) * sample_rate)) + 1)
            output = np.zeros(length, dtype=np.float32)
            for start_seconds, end_seconds, pitch, velocity in events:
                note_seconds = max(0.001, end_seconds - start_seconds)
                render_seconds = note_seconds + 0.07
                count = max(1, int(round(render_seconds * sample_rate)))
                start_sample = max(0, int(round(start_seconds * sample_rate)))
                end_sample = min(length, start_sample + count)
                if end_sample <= start_sample:
                    continue
                count = end_sample - start_sample
                time = np.arange(count, dtype=np.float32) / sample_rate
                frequency = 440.0 * (2.0 ** ((pitch - 69) / 12.0))
                bend_points = (clip.controller_curves or {}).get("pitch_bend", [])
                if bend_points:
                    control_step = 0.01
                    control_times = np.arange(0.0, render_seconds + control_step, control_step, dtype=np.float32)
                    control_freqs = np.empty_like(control_times)
                    for index, control_time in enumerate(control_times):
                        absolute_seconds = clip_start_seconds + start_seconds + float(control_time)
                        absolute_tick = project.seconds_to_ticks_float(absolute_seconds)
                        bend = control_value_at(bend_points, absolute_tick - clip.start_ticks, "pitch_bend")
                        ratio = 2.0 ** (((bend / 8192.0) * 2.0) / 12.0)
                        control_freqs[index] = frequency * ratio
                    instantaneous_frequency = np.interp(time, control_times, control_freqs)
                    phase = 2.0 * np.pi * np.cumsum(instantaneous_frequency) / sample_rate
                else:
                    phase = 2.0 * np.pi * frequency * time
                triangle = (2.0 / np.pi) * np.arcsin(np.sin(phase))
                harmonic = np.sin(2.0 * phase) * 0.18
                velocity_gain = 0.055 + (max(1, min(127, velocity)) / 127.0) * 0.12
                attack_end = 0.008
                decay_end = min(0.42, max(0.08, (note_seconds + 0.07) * 0.45))
                release_start = max(0.01, note_seconds - 0.018)
                envelope = np.full(count, 0.0001, dtype=np.float32)
                attack = time <= min(attack_end, count / sample_rate)
                if np.any(attack):
                    envelope[attack] = 0.0001 * np.power(velocity_gain / 0.0001, np.clip(time[attack] / attack_end, 0.0, 1.0))
                if decay_end > attack_end:
                    decay = (time > attack_end) & (time <= decay_end)
                    envelope[decay] = velocity_gain * np.power(0.38, (time[decay] - attack_end) / (decay_end - attack_end))
                sustain = (time > decay_end) & (time < release_start)
                envelope[sustain] = velocity_gain * 0.38
                release = time >= release_start
                if np.any(release):
                    if release_start <= attack_end:
                        release_level = 0.0001 * ((velocity_gain / 0.0001) ** min(1.0, release_start / attack_end))
                    elif release_start <= decay_end and decay_end > attack_end:
                        release_level = velocity_gain * (0.38 ** ((release_start - attack_end) / (decay_end - attack_end)))
                    else:
                        release_level = velocity_gain * 0.38
                    envelope[release] = 0.0001 + (release_level - 0.0001) * np.exp(-(time[release] - release_start) / 0.018)
                output[start_sample:end_sample] += (triangle + harmonic) * envelope
            stereo = output[:, None]
        stereo = _apply_midi_clip_fades(stereo, project, clip, sample_rate)
        stereo = _apply_midi_automatic_crossfades(stereo, project, track, clip, sample_rate)
        clip_renderings.append((clip_start_seconds, stereo))
    if not clip_renderings:
        return None
    combined: np.ndarray | None = None
    for clip_start_seconds, stereo in clip_renderings:
        start_sample = max(0, int(round(clip_start_seconds * sample_rate)))
        combined = _accumulate_timeline_buffer(combined, stereo, start_sample)
    if combined is None:
        return None
    effected = apply_effect_chain(combined, sample_rate, track.effects, preserve_tail=preserve_tail)
    processed = _apply_track_mix(project, track, effected, sample_rate) if apply_track_mixdown else effected
    return processed.astype(np.float32), sample_rate


def _apply_disabled_vocal_clip_mutes(data: np.ndarray, project: Project, track, sample_rate: int) -> np.ndarray:
    """Mute deactivated vocal-clip spans in a whole-track rendered vocal source.

    This guard keeps playback/export truthful even when the referenced whole-track
    render is stale. Fresh renders already omit those notes, so applying the same
    span gate is idempotent. The short edge ramps avoid playback clicks.
    """
    disabled = [clip for clip in getattr(track, "vocal_clips", []) or [] if clip.disabled]
    if not disabled or not len(data):
        return data
    gain = np.ones((len(data), 1), dtype=np.float32)
    ramp = max(1, int(round(0.008 * sample_rate)))
    for clip in disabled:
        start_seconds = project.ticks_to_seconds(int(clip.start_ticks))
        end_seconds = project.ticks_to_seconds(int(clip.start_ticks) + int(clip.duration_ticks))
        start = max(0, min(len(data), int(round(start_seconds * sample_rate))))
        end = max(0, min(len(data), int(round(end_seconds * sample_rate))))
        if end <= start:
            continue
        down_start = max(0, start - ramp)
        up_end = min(len(data), end + ramp)
        if start > down_start:
            gain[down_start:start] *= np.linspace(1.0, 0.0, start - down_start, dtype=np.float32)[:, None]
        gain[start:end] = 0.0
        if up_end > end:
            gain[end:up_end] *= np.linspace(0.0, 1.0, up_end - end, dtype=np.float32)[:, None]
    return (data * gain).astype(data.dtype, copy=False)


def _independent_vocal_clip_sources(project: Project, track) -> list[tuple[Path, int, float]] | None:
    """Return fresh independently rendered vocal clips, or None when any input is stale/unsupported."""
    sources = independent_vocal_clip_render_sources(project, track)
    if sources is None:
        return None
    return [(path, int(clip.start_ticks), float(getattr(clip, "render_preroll_seconds", 0.0) or 0.0)) for clip, path in sources]

def _widen_audio_channels(data: np.ndarray, target_channels: int) -> np.ndarray:
    if data.shape[1] == target_channels:
        return data
    widened = np.zeros((len(data), target_channels), dtype=data.dtype)
    if data.shape[1] == 1 and target_channels >= 2:
        widened[:, :2] = np.repeat(data[:, :1], 2, axis=1)
        return widened
    widened[:, :data.shape[1]] = data
    return widened


def _accumulate_timeline_buffer(combined: np.ndarray | None, chunk: np.ndarray, offset_samples: int) -> np.ndarray:
    if chunk.ndim == 1:
        chunk = chunk[:, None]
    offset = max(0, int(offset_samples))
    end = offset + len(chunk)
    target_channels = max(chunk.shape[1], combined.shape[1] if combined is not None else 0)
    target_length = max(end, len(combined) if combined is not None else 0)
    if combined is None:
        combined = np.zeros((target_length, target_channels), dtype=np.float32)
    elif len(combined) < target_length or combined.shape[1] < target_channels:
        next_combined = np.zeros((target_length, target_channels), dtype=np.float32)
        next_combined[:len(combined)] = _widen_audio_channels(combined, target_channels)
        combined = next_combined
    prepared = _widen_audio_channels(chunk, target_channels)
    combined[offset:end] += prepared.astype(np.float32, copy=False)
    return combined


def _frozen_cache_buffer(project: Project, track, sample_rate: int, apply_track_mixdown: bool) -> tuple[np.ndarray, int] | None:
    """Decode an authoritative fresh freeze cache without reapplying baked effects."""
    if not frozen_track_is_fresh(project, track):
        return None
    state = track.frozen
    if state is None:
        return None
    path = _resolve(state.audio_path)
    if not path.exists():
        return None
    try:
        data, source_rate = read_audio(path)
    except Exception:
        return None
    if source_rate != sample_rate:
        data = resample_linear(data, source_rate, sample_rate)
    if data.ndim == 1:
        data = data[:, None]
    processed = _apply_track_mix(project, track, data, sample_rate) if apply_track_mixdown else data
    return processed.astype(np.float32, copy=False), sample_rate


def _track_audio_buffers(
    project: Project,
    track,
    sample_rate: int,
    apply_track_mixdown: bool = True,
    clip_ids: set[str] | None = None,
    preserve_tail: bool = True,
) -> list[tuple[np.ndarray, int]]:
    """Decode one track's render/clips into unified timeline-positioned export buffers."""
    frozen = _frozen_cache_buffer(project, track, sample_rate, apply_track_mixdown)
    if frozen is not None:
        return [frozen]
    buffers: list[tuple[np.ndarray, int]] = []
    midi_buffer = _midi_track_buffer(project, track, sample_rate, apply_track_mixdown, preserve_tail=preserve_tail) if clip_ids is None else None
    if midi_buffer is not None:
        buffers.append(midi_buffer)
    clip_paths = {str(_resolve(clip.path)) for clip in track.clips}
    sources: list[tuple[Path, AudioClip | None, int | None]] = []
    independent_vocal_sources = _independent_vocal_clip_sources(project, track) if clip_ids is None else None
    independent_overlay_mix = None
    if independent_vocal_sources is None and clip_ids is None and track.type == "vocal":
        independent_overlay_mix = independent_vocal_mix_audio(project, track)
    combined: np.ndarray | None = None
    if independent_vocal_sources is not None:
        for path, start_ticks, preroll_s in independent_vocal_sources:
            data, sr = read_audio(path)
            if sr != sample_rate:
                data = resample_linear(data, sr, sample_rate)
            timeline_offset, data = position_vocal_clip_audio(project, start_ticks, preroll_s, data, sample_rate)
            combined = _accumulate_timeline_buffer(combined, data, timeline_offset)
    elif independent_overlay_mix is not None:
        data, source_rate = independent_overlay_mix
        if source_rate != sample_rate:
            data = resample_linear(data, source_rate, sample_rate)
        combined = _accumulate_timeline_buffer(combined, data, 0)
    elif _track_uses_track_render_path(track) and clip_ids is None:
        render_path = _resolve(track.render_path)
        if str(render_path) not in clip_paths:
            sources.append((render_path, None, None))
    frozen_clip_id = track.frozen.audio_clip_id if getattr(track, "frozen", None) is not None else None
    sources.extend(
        (_resolve(clip.path), clip, None)
        for clip in track.clips
        if not clip.disabled and clip.id != frozen_clip_id and (clip_ids is None or clip.id in clip_ids)
    )
    for path, clip, vocal_source_start_ticks in sources:
        if not path.exists():
            continue
        data, sr = read_audio(path)
        if sr != sample_rate:
            data = resample_linear(data, sr, sample_rate)
        if data.ndim == 1:
            data = data[:, None]
        start_ticks = getattr(clip, "start_ticks", 0) if clip is not None else (vocal_source_start_ticks or 0)
        source_offset_ticks = getattr(clip, "offset_ticks", 0) if clip is not None else 0
        duration_ticks = getattr(clip, "duration_ticks", None) if clip is not None else None
        source_offset_seconds = project.seconds_between_ticks(start_ticks - source_offset_ticks, start_ticks) if clip is not None else project.ticks_to_seconds(source_offset_ticks)
        source_start = int(round(source_offset_seconds * sample_rate))
        source_end = len(data)
        if duration_ticks is not None:
            duration_seconds = project.tick_duration_seconds(start_ticks, duration_ticks) if clip is not None else project.ticks_to_seconds(duration_ticks)
            source_end = min(source_end, source_start + int(round(duration_seconds * sample_rate)))
        data = data[max(0, source_start):max(0, source_end)]
        if not len(data):
            continue
        if clip is not None:
            data = _apply_clip_fades(data, project, clip, sample_rate)
            data = apply_automatic_crossfades(data, project, track, clip, sample_rate)
        elif track.type == "vocal" and vocal_source_start_ticks is None:
            data = _apply_disabled_vocal_clip_mutes(data, project, track, sample_rate)
        timeline_offset = int(round(project.ticks_to_seconds(start_ticks) * sample_rate))
        clip_gain = 10.0 ** ((getattr(clip, "gain_db", 0.0) if clip is not None else 0.0) / 20.0)
        combined = _accumulate_timeline_buffer(combined, data * clip_gain, timeline_offset)
    if combined is not None and len(combined):
        roomed = apply_room_effect(
            combined,
            sample_rate,
            project.room_size,
            track.room_x,
            track.room_distance,
            track.type,
            preserve_tail=preserve_tail,
        )
        effected = apply_effect_chain(roomed, sample_rate, track.effects, preserve_tail=preserve_tail)
        processed = _apply_track_mix(project, track, effected, sample_rate) if apply_track_mixdown else effected
        buffers.append((processed, sample_rate))
    return buffers

def _validated_export_range_seconds(project: Project, start_ticks: int | None, end_ticks: int | None) -> tuple[float, float, int, int] | None:
    """Validate a musical export range and convert it through the project tempo map."""
    if start_ticks is None and end_ticks is None:
        return None
    if start_ticks is None or end_ticks is None:
        raise ValueError("export range requires both start_ticks and end_ticks")
    start = int(start_ticks)
    end = int(end_ticks)
    if start < 0:
        raise ValueError("export range start_ticks must be nonnegative")
    if end <= start:
        raise ValueError("export range end_ticks must be greater than start_ticks")
    return project.ticks_to_seconds(start), project.ticks_to_seconds(end), start, end


def _slice_timeline_mix(samples: np.ndarray, sample_rate: int, range_seconds: tuple[float, float, int, int] | None) -> np.ndarray:
    """Slice an absolute-timeline mix, preserving trailing silence inside the requested range."""
    if range_seconds is None:
        return samples
    start_seconds, end_seconds, _, _ = range_seconds
    start = int(round(start_seconds * sample_rate))
    end = int(round(end_seconds * sample_rate))
    if end <= start:
        raise ValueError("export range resolves to an empty audio segment")
    channels = samples.shape[1] if samples.ndim == 2 else 2
    if len(samples) < end:
        padding = np.zeros((end - len(samples), channels), dtype=np.float32)
        samples = np.concatenate([samples, padding], axis=0) if len(samples) else padding
    return samples[start:end]


def _sum_buffers_without_gain_correction(buffers: list[tuple[np.ndarray, int]], sample_rate: int) -> np.ndarray:
    """Sum timeline-aligned buffers without inserting hidden per-node peak normalization."""
    arrays: list[np.ndarray] = []
    max_len = 0
    for data, source_rate in buffers:
        if source_rate != sample_rate:
            data = resample_linear(data, source_rate, sample_rate)
        if data.ndim == 1:
            data = data[:, None]
        if data.shape[1] == 1:
            data = data.repeat(2, axis=1)
        arrays.append(np.asarray(data[:, :2], dtype=np.float32))
        max_len = max(max_len, len(data))
    if not arrays:
        return np.zeros((0, 2), dtype=np.float32)
    mixed = np.zeros((max_len, 2), dtype=np.float32)
    for data in arrays:
        mixed[:len(data)] += data
    return mixed


def _apply_bus_mix(bus, data: np.ndarray) -> np.ndarray:
    """Apply static bus volume/pan with the same stereo-panner law as source tracks."""
    if not len(data):
        return data
    pans = np.full(len(data), float(bus.pan), dtype=np.float32)
    return _apply_stereo_panner_series(data, pans) * float(bus.volume)


def _accumulate_routing_input(existing: np.ndarray | None, contribution: np.ndarray) -> np.ndarray:
    return _accumulate_timeline_buffer(existing, contribution, 0)


def _distribute_routed_output(owner, data: np.ndarray, bus_inputs: dict[str, np.ndarray | None], master_inputs: list[tuple[np.ndarray, int]], sample_rate: int) -> None:
    """Send one post-fader node output to its direct target and additive bus sends."""
    if not len(data):
        return
    direct = output_target(owner.output_target)
    if direct == MASTER_OUTPUT_TARGET:
        master_inputs.append((data, sample_rate))
    else:
        bus_inputs[direct] = _accumulate_routing_input(bus_inputs.get(direct), data)
    for send in active_sends(owner):
        contribution = data * float(send.level)
        target = str(send.target_bus_id)
        bus_inputs[target] = _accumulate_routing_input(bus_inputs.get(target), contribution)


def _routed_master_input_buffers(project: Project, sample_rate: int) -> list[tuple[np.ndarray, int]]:
    """Render source tracks through the validated mixer-bus DAG into pre-master inputs."""
    master_inputs: list[tuple[np.ndarray, int]] = []
    bus_inputs: dict[str, np.ndarray | None] = {bus.id: None for bus in project.buses}

    for track in audible_tracks(project):
        source_buffers = _track_audio_buffers(project, track, sample_rate)
        post_fader = _sum_buffers_without_gain_correction(source_buffers, sample_rate)
        if len(post_fader):
            _distribute_routed_output(track, post_fader, bus_inputs, master_inputs, sample_rate)

    for bus in bus_topology(project):
        input_buffer = bus_inputs.get(bus.id)
        if input_buffer is None or not len(input_buffer) or bus.mute:
            continue
        effected = apply_effect_chain(input_buffer, sample_rate, bus.effects, preserve_tail=True)
        post_fader = _apply_bus_mix(bus, effected)
        _distribute_routed_output(bus, post_fader, bus_inputs, master_inputs, sample_rate)

    return master_inputs


def _project_master_mix(project: Project, sample_rate: int) -> np.ndarray:
    """Render the pre-mastering project mix including bus routing and master effects."""
    validate_project_routing(project)
    if project_uses_bus_routing(project):
        buffers = _routed_master_input_buffers(project, sample_rate)
    else:
        # Preserve the long-standing flat summation exactly when no active routing
        # edge exists; merely adding an unused bus must not change exported samples.
        buffers = []
        for track in audible_tracks(project):
            buffers.extend(_track_audio_buffers(project, track, sample_rate))
    video_buffer = _embedded_video_audio_buffer(project, sample_rate)
    if video_buffer is not None:
        buffers.append(video_buffer)
    if not project.chord_track.mute and project.chord_track.clips and not _any_active_solo(project):
        chord_audio = render_chord_track_audio(project, sample_rate)
        if len(chord_audio):
            buffers.append((chord_audio * project.chord_track.volume, sample_rate))
    mixed = mix_tracks(buffers, sample_rate=sample_rate, prevent_clipping=False)
    return apply_effect_chain(mixed, sample_rate, project.master_effects, preserve_tail=True)



def render_master_range_input(project: Project, output_path: Path, start_ticks: int, end_ticks: int, sample_rate: int = 48000) -> Path:
    """Write a non-loudness-normalized exact master-range mixture for use as model input."""
    mixed = _project_master_mix(project, sample_rate)
    mixed = _slice_timeline_mix(mixed, sample_rate, _validated_export_range_seconds(project, start_ticks, end_ticks))
    mixed = mixed * project_master_volume(project)
    peak = float(np.max(np.abs(mixed))) if len(mixed) else 0.0
    if not len(mixed) or not np.isfinite(mixed).all() or peak <= 1e-7:
        raise ValueError("music enhancement selection contains no audible audio")
    if peak > 0.98:
        mixed = mixed * (0.98 / peak)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    write_wav(output_path, mixed, sample_rate, normalize=False)
    return output_path


def render_master_context_input(project: Project, output_path: Path, minimum_duration_seconds: float | None = None, sample_rate: int = 48000) -> Path:
    """Write the exact non-normalized master mixture as model context, padding only after truthfully rendering it.

    ACE-Step source-conditioned generation locks output duration to the input file.
    Full-project context therefore must be a real full-project render, optionally
    zero-padded past the last project audio so a late time selection remains inside
    the represented timeline. Silence validation happens before that padding.
    """
    mixed = _project_master_mix(project, sample_rate) * project_master_volume(project)
    peak = float(np.max(np.abs(mixed))) if len(mixed) else 0.0
    if not len(mixed) or not np.isfinite(mixed).all() or peak <= 1e-7:
        raise ValueError("full-project context contains no audible audio")
    if peak > 0.98:
        mixed = mixed * (0.98 / peak)
    if minimum_duration_seconds is not None:
        minimum_frames = int(math.ceil(float(minimum_duration_seconds) * sample_rate))
        if len(mixed) < minimum_frames:
            padding = np.zeros((minimum_frames - len(mixed), mixed.shape[1]), dtype=mixed.dtype)
            mixed = np.concatenate([mixed, padding], axis=0)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    write_wav(output_path, mixed, sample_rate, normalize=False)
    return output_path



def export_master_wav(project: Project, output_path: Path, sample_rate: int = 48000, start_ticks: int | None = None, end_ticks: int | None = None) -> Path:
    mixed = _project_master_mix(project, sample_rate)
    mixed = _slice_timeline_mix(mixed, sample_rate, _validated_export_range_seconds(project, start_ticks, end_ticks))
    master_volume = project_master_volume(project)
    if abs(master_volume - 1.0) <= 1e-9:
        write_standards_compliant_master(mixed, output_path, sample_rate)
        return output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bdf-studio-master-", dir=output_path.parent) as temporary:
        staged = Path(temporary) / "master.wav"
        write_standards_compliant_master(mixed, staged, sample_rate)
        rendered, rendered_sr = read_audio(staged)
        scaled = rendered * master_volume
        if master_volume > 1.0:
            scaled = apply_master_limiter(
                scaled,
                rendered_sr,
                EffectInstance(
                    type="master_limiter",
                    master_limiter=LimiterSettings(
                        gain_db=0.0,
                        ceiling_db=LOUDNESS_TRUE_PEAK_TARGET_DBTP,
                        attack_ms=2.0,
                        release_ms=50.0,
                    ),
                ),
            )
        write_wav(staged, scaled, rendered_sr, normalize=False)
        atomic_replace(staged, output_path)
    return output_path



def export_compressed_master(project: Project, output_path: Path, fmt: str, sample_rate: int = 48000, start_ticks: int | None = None, end_ticks: int | None = None) -> Path:
    """Encode the same standards-compliant master as a distribution audio file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    codec_args = {
        "mp3": ["-codec:a", "libmp3lame", "-b:a", "320k"],
        "flac": ["-codec:a", "flac", "-compression_level", "8"],
        "ogg": ["-codec:a", "libvorbis", "-q:a", "6"],
    }
    if fmt not in codec_args:
        raise ValueError(f"unsupported compressed master format: {fmt}")
    with tempfile.TemporaryDirectory(prefix="bdf-studio-encode-", dir=output_path.parent) as temporary:
        wav = Path(temporary) / "master.wav"
        staged = Path(temporary) / f"encoded.{fmt}"
        export_master_wav(project, wav, sample_rate=sample_rate, start_ticks=start_ticks, end_ticks=end_ticks)
        if sf.info(str(wav)).frames == 0:
            raise ValueError("project contains no audible or rendered audio frames to export")
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file,pipe", "-i", str(wav),
            "-metadata", f"title={project.title}",
            *codec_args[fmt],
            str(staged),
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, **subprocess_no_window_kwargs())
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"ffmpeg {fmt.upper()} encode failed: {exc}") from exc
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg {fmt.upper()} encode failed:\n{(result.stderr or result.stdout)[-4000:]}")
        if not staged.exists() or staged.stat().st_size < 100:
            raise RuntimeError(f"ffmpeg produced no valid {fmt.upper()} output at {output_path}")
        atomic_replace(staged, output_path)
    return output_path

def export_stems_zip(project: Project, output_path: Path, sample_rate: int = 48000, start_ticks: int | None = None, end_ticks: int | None = None) -> Path:
    """Export audible tracks as individual post-volume WAV stems plus a truthful manifest."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    range_seconds = _validated_export_range_seconds(project, start_ticks, end_ticks)
    manifest = {"sample_rate": sample_rate, "format": "pcm_s24le wav", "processing": "active track insert effects and room effect with preserved decay tails, clip gain, clip fades, automatic same-track crossfades, static/automated track volume/pan, plus audible chord track stem and embedded video audio stem when present and unmuted; source stems are pre-bus and exclude send, bus, and master processing; no per-stem loudness normalization", "range_ticks": {"start": start_ticks, "end": end_ticks} if range_seconds is not None else None, "tracks": [], "skipped": []}
    used_names: set[str] = set()
    with tempfile.TemporaryDirectory(prefix="bdf-studio-stems-", dir=output_path.parent) as temporary:
        stem_dir = Path(temporary)
        if not project.chord_track.mute and project.chord_track.clips and not _any_active_solo(project):
            chord_audio = render_chord_track_audio(project, sample_rate)
            if len(chord_audio):
                chord_mixed = mix_tracks([(chord_audio * project.chord_track.volume, sample_rate)], sample_rate=sample_rate, prevent_clipping=False)
                chord_mixed = _slice_timeline_mix(chord_mixed, sample_rate, range_seconds)
                chord_peak = float(np.max(np.abs(chord_mixed))) if chord_mixed.size else 0.0
                if chord_peak > 0.98:
                    chord_mixed = (chord_mixed / (chord_peak / 0.98)).astype(np.float32, copy=False)
                    chord_peak = float(np.max(np.abs(chord_mixed)))
                if chord_mixed.size and chord_peak >= 1e-8:
                    chord_name = "00_Chord_Track.wav"
                    used_names.add(chord_name)
                    chord_path = stem_dir / chord_name
                    write_wav(chord_path, chord_mixed, sample_rate, normalize=False)
                    chord_rms = float(np.sqrt(np.mean(np.square(chord_mixed))))
                    manifest["tracks"].append({
                        "track_id": "chord_track",
                        "track_name": getattr(project.chord_track, "name", None) or "Chord Track",
                        "type": "chord",
                        "file": chord_name,
                        "peak": chord_peak,
                        "rms": chord_rms,
                        "volume": project.chord_track.volume,
                        "pan": 0.0,
                        "solo": False,
                        "mute": project.chord_track.mute,
                    })
        video_buffer = _embedded_video_audio_buffer(project, sample_rate)
        if video_buffer is not None:
            video_mixed = mix_tracks([video_buffer], sample_rate=sample_rate, prevent_clipping=False)
            video_mixed = _slice_timeline_mix(video_mixed, sample_rate, range_seconds)
            video_peak = float(np.max(np.abs(video_mixed))) if video_mixed.size else 0.0
            if video_peak > 0.98:
                video_mixed = (video_mixed / (video_peak / 0.98)).astype(np.float32, copy=False)
                video_peak = float(np.max(np.abs(video_mixed)))
            if video_mixed.size and video_peak >= 1e-8:
                video_name = "00_Video_Track.wav"
                used_names.add(video_name)
                video_path = stem_dir / video_name
                write_wav(video_path, video_mixed, sample_rate, normalize=False)
                video_rms = float(np.sqrt(np.mean(np.square(video_mixed))))
                video_clip = project.video_track.clip
                manifest["tracks"].append({
                    "track_id": "video_track",
                    "track_name": (video_clip.label if video_clip is not None and video_clip.label else "Video Track"),
                    "type": "video",
                    "file": video_name,
                    "peak": video_peak,
                    "rms": video_rms,
                    "volume": project.video_track.volume,
                    "pan": 0.0,
                    "solo": project.video_track.solo,
                    "mute": project.video_track.mute,
                })
        for index, track in enumerate(audible_tracks(project), 1):
            buffers = _track_audio_buffers(project, track, sample_rate)
            mixed = mix_tracks(buffers, sample_rate=sample_rate, prevent_clipping=False)
            mixed = _slice_timeline_mix(mixed, sample_rate, range_seconds)
            peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
            if peak > 0.98:
                mixed = (mixed / (peak / 0.98)).astype(np.float32, copy=False)
                peak = float(np.max(np.abs(mixed)))
            if not len(mixed) or peak < 1e-8:
                manifest["skipped"].append({"track_id": track.id, "track_name": track.name, "reason": "no audible decoded audio"})
                continue
            base = sanitize_filename_component(
                re.sub(r"[^\w.-]+", "_", track.name).strip("._") or f"track_{index}",
                fallback=f"track_{index}",
            )
            name = f"{index:02d}_{base}.wav"
            while name in used_names:
                name = f"{index:02d}_{base}_{len(used_names)}.wav"
            used_names.add(name)
            path = stem_dir / name
            write_wav(path, mixed, sample_rate, normalize=False)
            rms = float(np.sqrt(np.mean(np.square(mixed)))) if mixed.size else 0.0
            manifest["tracks"].append({"track_id": track.id, "track_name": track.name, "type": track.type.value, "file": name, "peak": peak, "rms": rms, "volume": track.volume, "pan": track.pan, "solo": track.solo, "mute": track.mute})
        if not manifest["tracks"]:
            raise RuntimeError("no audible track audio available for stem export")
        manifest_path = stem_dir / "stems_manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        staged_zip = stem_dir / "stems.zip"
        with zipfile.ZipFile(staged_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(manifest_path, "stems_manifest.json")
            for item in manifest["tracks"]:
                archive.write(stem_dir / item["file"], item["file"])
        atomic_replace(staged_zip, output_path)
    return output_path


def _ass_timestamp(seconds: float) -> str:
    centiseconds = max(0, int(round(seconds * 100)))
    h, rem = divmod(centiseconds, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    return (
        text.replace("\r\n", "\n")
        .replace("\r", "")
        .replace("\\", "\\\\")
        .replace("{", "｛")
        .replace("}", "｝")
        .replace("\n", "\\N")
    )


KARAOKE_THEMES = {
    "midnight": ("0x080C18", "0x191536", "0x05070D"),
    "ember": ("0x160806", "0x3B1512", "0x070404"),
    "forest": ("0x06130D", "0x123326", "0x030806"),
    "monochrome": ("0x080808", "0x202020", "0x030303"),
}


def _hex_color(value: object, default: str) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        return text.lower()
    return default


def _ass_color(hex_color: str) -> str:
    red = int(hex_color[1:3], 16)
    green = int(hex_color[3:5], 16)
    blue = int(hex_color[5:7], 16)
    return f"&H00{blue:02X}{green:02X}{red:02X}"


def _bounded_int(value: object, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return max(minimum, min(maximum, default))
    try:
        if isinstance(value, float) and not math.isfinite(value):
            number = default
        else:
            number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(minimum, min(maximum, number))


def _bounded_float(value: object, default: float, minimum: float, maximum: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        number = default
    return max(minimum, min(maximum, number))


def _font_family(value: object) -> str:
    fallback = default_karaoke_font_family()
    text = str(value or fallback).strip()
    text = "".join(ch for ch in text if ch not in ",\r\n\t" and ord(ch) >= 32)
    return (text or fallback)[:80]


def _coerce_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"false", "0", "no", "off", ""}:
            return False
        if lowered in {"true", "1", "yes", "on"}:
            return True
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def karaoke_style_settings(project: Project) -> dict[str, object]:
    raw = (project.metadata or {}).get("karaoke_style") or {}
    if not isinstance(raw, dict):
        raw = {}
    theme = str(raw.get("background_theme") or "midnight")
    raw_scene = str(raw.get("scene_template") or "custom").strip()
    scene_template = raw_scene if raw_scene in KARAOKE_SCENE_TEMPLATE_IDS else "custom"
    return {
        "font_size": _bounded_int(raw.get("font_size", 66), 66, 36, 96),
        "lane_spacing": _bounded_int(raw.get("lane_spacing", 76), 76, 52, 112),
        "sung_color": _hex_color(raw.get("sung_color"), "#ffb000"),
        "unsung_color": _hex_color(raw.get("unsung_color"), "#d9d9d9"),
        "background_theme": theme if theme in KARAOKE_THEMES else "midnight",
        "background_motion": _coerce_bool(raw.get("background_motion", True), True),
        "show_title": _coerce_bool(raw.get("show_title", True), True),
        "show_brand": _coerce_bool(raw.get("show_brand", True), True),
        "font_family": _font_family(raw.get("font_family")),
        "lyric_position": str(raw.get("lyric_position") or "bottom") if str(raw.get("lyric_position") or "bottom") in {"bottom", "center", "top"} else "bottom",
        "lyric_bold": _coerce_bool(raw.get("lyric_bold", True), True),
        "outline_width": _bounded_int(raw.get("outline_width", 4), 4, 0, 8),
        "shadow_depth": _bounded_int(raw.get("shadow_depth", 1), 1, 0, 6),
        "letter_spacing": _bounded_int(raw.get("letter_spacing", 1), 1, 0, 8),
        "lane_font_step": _bounded_int(raw.get("lane_font_step", 5), 5, 0, 12),
        "background_effect": str(raw.get("background_effect") or "clean") if str(raw.get("background_effect") or "clean") in {"clean", "texture", "grid", "stage", "aurora", "broadcast", "minimal_card", "vertical_card", "vinyl", "stage_pulse"} else "clean",
        "aspect_ratio": str(raw.get("aspect_ratio") or "16:9") if str(raw.get("aspect_ratio") or "16:9") in {"16:9", "9:16"} else "16:9",
        "scene_template": scene_template,
        "primary_color": _hex_color(raw.get("primary_color"), "#151a2a"),
        "primary_color_explicit": "primary_color" in raw,
        "accent_color": _hex_color(raw.get("accent_color"), _hex_color(raw.get("visualizer_color"), "#58a6ff")),
        "visualizer": str(raw.get("visualizer") or "off") if str(raw.get("visualizer") or "off") in {"off", "waveform", "spectrum"} else "off",
        "visualizer_color": _hex_color(raw.get("visualizer_color"), "#58a6ff"),
        "visualizer_height": _bounded_int(raw.get("visualizer_height", 140), 140, 72, 240),
        "visualizer_opacity": _bounded_float(raw.get("visualizer_opacity", 0.55), 0.55, 0.2, 0.9),
        "visualizer_position": str(raw.get("visualizer_position") or "bottom") if str(raw.get("visualizer_position") or "bottom") in {"bottom", "center", "top"} else "bottom",
    }


def karaoke_video_geometry(project: Project) -> tuple[int, int]:
    """Return the native output geometry for the validated lyric-video aspect."""
    style = karaoke_style_settings(project)
    return (1080, 1920) if style["aspect_ratio"] == "9:16" else (1920, 1080)


def karaoke_lyric_phrases(project: Project) -> list[tuple[str, list[tuple[float, float, str]]]]:
    """Group vocal notes into timed karaoke phrases, folding '-' melisma tokens into the prior syllable."""
    phrases: list[tuple[str, list[tuple[float, float, str]]]] = []
    for track in project.vocal_tracks():
        current: list[tuple[float, float, str]] = []
        previous_end: float | None = None
        for note in track.active_vocal_notes():
            lyric = note.lyric.strip()
            if not lyric:
                continue
            note_start = project.ticks_to_seconds(note.start_ticks)
            note_end = project.ticks_to_seconds(note.end_ticks)
            if lyric == "-":
                if current and previous_end is not None and note_start - previous_end <= 0.02:
                    last_start, last_end, last_lyric = current[-1]
                    extended_end = max(last_end, note_end)
                    current[-1] = (last_start, extended_end, last_lyric)
                    previous_end = extended_end
                continue
            if current and previous_end is not None and note_start - previous_end <= 0.02:
                current.append((note_start, note_end, lyric))
            else:
                if current:
                    phrases.append((track.id, current))
                current = [(note_start, note_end, lyric)]
            previous_end = note_end
        if current:
            phrases.append((track.id, current))
    phrases.sort(key=lambda item: item[1][0][0])
    return phrases


_KARAOKE_BREAK_PUNCT = set("，。！？、；：,.!?;:·—… ")


def _karaoke_horizontal_margin(play_res_x: int, vertical: bool) -> int:
    """Keep at least 8% safe horizontal margin on each side of the lyric frame."""
    return max(88 if vertical else 154, math.ceil(play_res_x * 0.08))


def _estimate_ass_char_width(ch: str, font_size: int, letter_spacing: int, bold: bool = True) -> float:
    if ch.isspace():
        base = font_size * 0.34
    elif unicodedata.east_asian_width(ch) in {"W", "F"}:
        base = font_size * (1.06 if bold else 1.0)
    elif ch.isupper() or ch.isdigit():
        base = font_size * (0.66 if bold else 0.60)
    else:
        base = font_size * (0.58 if bold else 0.52)
    return base + max(0, letter_spacing)


def _estimate_ass_text_width(text: str, font_size: int, letter_spacing: int, bold: bool = True) -> float:
    return sum(_estimate_ass_char_width(ch, font_size, letter_spacing, bold) for ch in text)


def _split_ass_single_text_lines(text: str, max_width: float, font_size: int, letter_spacing: int, bold: bool = True) -> list[str]:
    """Split an overlong single-note lyric string into width-safe raw text lines."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "")
    if "\n" in cleaned:
        out: list[str] = []
        for part in cleaned.split("\n"):
            if part:
                out.extend(_split_ass_single_text_lines(part, max_width, font_size, letter_spacing, bold))
        return out or [cleaned]
    if _estimate_ass_text_width(cleaned, font_size, letter_spacing, bold) <= max_width or len(cleaned) <= 1:
        return [cleaned]
    total_width = _estimate_ass_text_width(cleaned, font_size, letter_spacing, bold)
    target_lines = max(2, math.ceil(total_width / max_width))
    target_width = total_width / target_lines
    wrapped_lines: list[str] = []
    current: list[str] = []
    current_width = 0.0
    for idx, ch in enumerate(cleaned):
        ch_w = _estimate_ass_char_width(ch, font_size, letter_spacing, bold)
        remaining = len(cleaned) - idx
        if current and (current_width + ch_w > max_width or (current_width >= target_width * 0.92 and remaining > 1 and ch in _KARAOKE_BREAK_PUNCT)):
            wrapped_lines.append("".join(current))
            current = []
            current_width = 0.0
        current.append(ch)
        current_width += ch_w
        if current_width >= target_width and ch in _KARAOKE_BREAK_PUNCT and idx + 1 < len(cleaned):
            wrapped_lines.append("".join(current))
            current = []
            current_width = 0.0
    if current:
        wrapped_lines.append("".join(current))
    return wrapped_lines or [cleaned]


def _wrap_ass_single_text(text: str, max_width: float, font_size: int, letter_spacing: int, bold: bool = True) -> str:
    """Insert explicit \\N breaks into an overlong single-note lyric string."""
    return r"\N".join(
        _ass_escape(line) for line in _split_ass_single_text_lines(text, max_width, font_size, letter_spacing, bold)
    )


def _wrap_karaoke_phrase_lines(
    phrase: list[tuple[float, float, str]],
    max_width: float,
    font_size: int,
    letter_spacing: int,
    bold: bool = True,
) -> list[list[tuple[float, float, str]]]:
    """Break a karaoke note phrase into width-safe balanced visual lines."""
    if not phrase:
        return []
    widths = [_estimate_ass_text_width(lyric, font_size, letter_spacing, bold) for _s, _e, lyric in phrase]
    total_width = sum(widths)
    if total_width <= max_width or len(phrase) == 1:
        return [phrase]

    line_count = max(2, math.ceil(total_width / max_width))
    target_width = min(max_width, total_width / line_count)
    result: list[list[tuple[float, float, str]]] = []
    start = 0
    n = len(phrase)
    while start < n:
        remaining_width = sum(widths[start:])
        if remaining_width <= max_width:
            result.append(phrase[start:])
            break
        acc = 0.0
        hard_end = start
        while hard_end < n and (hard_end == start or acc + widths[hard_end] <= max_width):
            acc += widths[hard_end]
            hard_end += 1
        # Prefer a balanced split close to target_width (or punctuation break near it).
        best_end = hard_end
        best_score = float("inf")
        scan_acc = 0.0
        for idx in range(start, hard_end):
            scan_acc += widths[idx]
            cut = idx + 1
            if cut >= n:
                continue
            if scan_acc < max_width * 0.45:
                continue
            score = abs(scan_acc - target_width)
            lyric = phrase[idx][2]
            if lyric and lyric[-1] in _KARAOKE_BREAK_PUNCT:
                score -= font_size * 0.8
            if score < best_score:
                best_score = score
                best_end = cut
        result.append(phrase[start:best_end])
        start = best_end
    return result


def karaoke_vinyl_layout(width: int, height: int) -> dict[str, int]:
    """Return centered vinyl disc and spectrum ring coordinates for the given frame."""
    vertical = height > width
    ring_size = _even_at_least_two(min(660, height * 0.58, width * 0.58))
    vinyl_size = _even_at_least_two(ring_size * 0.76)
    ring_x = (width - ring_size) // 2
    ring_y = max(70, (height - ring_size) // 2 - (int(height * 0.06) if vertical else 0))
    vinyl_x = ring_x + (ring_size - vinyl_size) // 2
    vinyl_y = ring_y + (ring_size - vinyl_size) // 2
    return {
        "ring_size": ring_size,
        "vinyl_size": vinyl_size,
        "ring_x": ring_x,
        "ring_y": ring_y,
        "vinyl_x": vinyl_x,
        "vinyl_y": vinyl_y,
    }


def build_karaoke_ass(project: Project, duration: float, time_offset: float = 0.0) -> str:
    """Build the UTF-8 ASS karaoke subtitle script with melisma-folded \\kf sweeps."""
    phrases = karaoke_lyric_phrases(project)
    lane_ends: list[float] = []
    laned_phrases = []
    for track_id, phrase in phrases:
        phrase_start = phrase[0][0]
        phrase_end = phrase[-1][1]
        lane = next((index for index, end in enumerate(lane_ends) if end <= phrase_start + 0.001), len(lane_ends))
        if lane == len(lane_ends):
            lane_ends.append(phrase_end)
        else:
            lane_ends[lane] = phrase_end
        laned_phrases.append((lane, track_id, phrase))
    lane_count = max(1, max((lane for lane, _track_id, _phrase in laned_phrases), default=0) + 1)
    style = karaoke_style_settings(project)
    play_res_x, play_res_y = karaoke_video_geometry(project)
    vertical = play_res_y > play_res_x
    horizontal_margin = _karaoke_horizontal_margin(play_res_x, vertical)
    base_margin_v = 320 if vertical else 96
    ui_margin = 58 if vertical else 72

    ui_font = str(style["font_family"])
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_res_x}",
        f"PlayResY: {play_res_y}",
        "WrapStyle: 0",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Title,{ui_font},{max(20, int(style['font_size'] * 0.46))},&H00E8EFFF,&H00E8EFFF,&HAA07101E,&H66000000,-1,0,0,0,100,100,1,0,1,2,0,7,{ui_margin},{ui_margin},44,1",
        f"Style: Brand,{ui_font},{max(16, int(style['font_size'] * 0.34))},&H00908EC8,&H00908EC8,&HAA07101E,&H66000000,0,0,0,0,100,100,1.5,0,1,1.5,0,9,{ui_margin},{ui_margin},42,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    lyric_style_names = []
    lane_font_sizes: list[int] = []
    for lane in range(lane_count):
        style_name = "Lyrics" if lane == 0 else f"LyricsLane{lane}"
        lyric_style_names.append(style_name)
        font_size = max(30, int(style['font_size']) - lane * int(style['lane_font_step']))
        lane_font_sizes.append(font_size)
        margin_v = base_margin_v + lane * int(style['lane_spacing'])
        alignment = {"bottom": 2, "center": 5, "top": 8}[str(style["lyric_position"])]
        bold = -1 if style["lyric_bold"] else 0
        lines.insert(9 + lane, f"Style: {style_name},{style['font_family']},{font_size},{_ass_color(str(style['sung_color']))},{_ass_color(str(style['unsung_color']))},&HCC07101E,&H66000000,{bold},0,0,0,100,100,{style['letter_spacing']},0,1,{style['outline_width']},{style['shadow_depth']},{alignment},{horizontal_margin},{horizontal_margin},{margin_v},1")
    video_end = _ass_timestamp(duration)
    if style["show_title"]:
        lines.append(f"Dialogue: 0,0:00:00.00,{video_end},Title,,0,0,0,,{_ass_escape(project.title)}")
    if style["show_brand"]:
        lines.append(f"Dialogue: 0,0:00:00.00,{video_end},Brand,,0,0,0,,BDF STUDIO")
    lyric_position = str(style["lyric_position"])
    center_x = play_res_x // 2
    lane_spacing = int(style["lane_spacing"])
    letter_spacing = int(style["letter_spacing"])
    outline_width = int(style["outline_width"])
    is_bold = bool(style["lyric_bold"])
    for lane, _track_id, phrase in laned_phrases:
        font_size = lane_font_sizes[lane]
        usable_width = max(float(font_size * 4), float(play_res_x - 2 * horizontal_margin - max(0, outline_width) * 2))
        raw_wrapped_lines = _wrap_karaoke_phrase_lines(phrase, usable_width, font_size, letter_spacing, is_bold)
        # Expand any single-note line whose own text wraps beyond one line into individual
        # visual lines with proportional sub-timings so every timed Dialogue page stays <= 2 lines.
        wrapped_lines: list[list[tuple[float, float, str]]] = []
        for visual_line in raw_wrapped_lines:
            if len(visual_line) == 1:
                note_start, note_end, lyric = visual_line[0]
                sub_lines = _split_ass_single_text_lines(lyric, usable_width, font_size, letter_spacing, is_bold)
                if len(sub_lines) > 1:
                    total_chars = max(1, sum(len(s) for s in sub_lines))
                    span = max(0.02, note_end - note_start)
                    t_cur = note_start
                    for idx_sub, sub_text in enumerate(sub_lines):
                        t_next = note_end if idx_sub == len(sub_lines) - 1 else (t_cur + span * (len(sub_text) / total_chars))
                        wrapped_lines.append([(t_cur, max(t_cur + 0.01, t_next), sub_text)])
                        t_cur = t_next
                    continue
            wrapped_lines.append(visual_line)
        # Group at most 2 visual lines per timed Dialogue page so ultra-long phrases stay readable.
        for page_start_idx in range(0, len(wrapped_lines), 2):
            page_lines = wrapped_lines[page_start_idx:page_start_idx + 2]
            page_notes = [note for visual_line in page_lines for note in visual_line]
            phrase_start = page_notes[0][0] - time_offset
            phrase_end = page_notes[-1][1] - time_offset
            if phrase_end <= 0:
                continue
            phrase_start = max(0.0, phrase_start)
            phrase_start_cs = max(0, int(round(phrase_start * 100)))
            if lyric_position == "center":
                lane_y = max(80, play_res_y // 2 - lane * lane_spacing)
                chunks = [f"{{\\pos({center_x},{lane_y})\\fad(160,140)}}"]
            else:
                chunks = ["{\\fad(160,140)}"]
            cursor_cs = 0
            for line_idx, visual_line in enumerate(page_lines):
                if line_idx > 0:
                    chunks.append(r"\N")
                for note_start, note_end, lyric in visual_line:
                    rel_start = max(0.0, note_start - time_offset)
                    rel_end = max(0.0, note_end - time_offset)
                    if rel_end <= 0:
                        continue
                    note_start_cs = max(0, int(round(rel_start * 100)) - phrase_start_cs)
                    if note_start_cs > cursor_cs:
                        gap_cs = note_start_cs - cursor_cs
                        chunks.append(f"{{\\k{gap_cs}}}")
                        cursor_cs += gap_cs
                    note_end_cs = max(0, int(round(rel_end * 100)) - phrase_start_cs)
                    duration_cs = max(1, note_end_cs - cursor_cs)
                    escaped = _ass_escape(lyric.replace("\r\n", " ").replace("\r", "").replace("\n", " "))
                    chunks.append(f"{{\\kf{duration_cs}}}{escaped}")
                    cursor_cs += duration_cs
            dialogue_end = max(phrase_end, (phrase_start_cs + cursor_cs) / 100.0)
            lines.append(
                f"Dialogue: 0,{_ass_timestamp(phrase_start)},{_ass_timestamp(dialogue_end)},{lyric_style_names[lane]},,0,0,0,,{''.join(chunks)}"
            )
    return "\n".join(lines) + "\n"


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    import struct
    import zlib

    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)


def _write_png_rgba(path: Path, width: int, height: int, pixel) -> None:
    """Write a small generated RGBA/RGB PNG using only the Python standard library."""
    import struct
    import zlib

    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            row.extend(pixel(x, y))
        rows.append(bytes(row))
    payload = b"".join(rows)
    data = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + _png_chunk(b"IDAT", zlib.compress(payload, 6))
        + _png_chunk(b"IEND", b"")
    )
    path.write_bytes(data)


def _rgb(hex_color: str) -> tuple[int, int, int]:
    return int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)


def _ffmpeg_hex(hex_color: str) -> str:
    return "0x" + hex_color[1:].upper()


def _write_vinyl_png(path: Path, size: int, accent: str, primary: str) -> None:
    """Generate BDF Studio's original vinyl/disc image locally; no stock or brand artwork."""
    accent_rgb = _rgb(accent)
    primary_rgb = _rgb(primary)
    center = (size - 1) / 2.0
    radius = size * 0.485

    def pixel(x: int, y: int) -> bytes:
        dx = x - center
        dy = y - center
        r = math.sqrt(dx * dx + dy * dy)
        if r > radius:
            return b"\x00\x00\x00\x00"
        angle = math.atan2(dy, dx)
        groove = 10 + int(8 * (0.5 + 0.5 * math.sin(r * 0.55)))
        highlight = 28 if -0.28 < angle < -0.08 and r > radius * 0.38 and x < center else 0
        red = min(255, groove + highlight)
        green = min(255, groove + highlight)
        blue = min(255, groove + 4 + highlight)
        alpha = 246
        if r < radius * 0.29:
            blend = min(1.0, r / (radius * 0.29))
            red = int(accent_rgb[0] * (1 - blend * 0.22))
            green = int(accent_rgb[1] * (1 - blend * 0.22))
            blue = int(accent_rgb[2] * (1 - blend * 0.22))
            alpha = 252
        if r < radius * 0.085:
            red, green, blue = primary_rgb
            alpha = 255
        if r < radius * 0.025:
            red = green = blue = 4
        if abs(r - radius * 0.68) < max(1.0, size * 0.004):
            red = min(255, red + 32)
            green = min(255, green + 32)
            blue = min(255, blue + 32)
        return bytes((red, green, blue, alpha))

    _write_png_rgba(path, size, size, pixel)


def _write_annulus_mask_png(path: Path, size: int) -> None:
    center = (size - 1) / 2.0
    inner = size * 0.365
    outer = size * 0.49
    feather = max(1.5, size * 0.008)

    def pixel(x: int, y: int) -> bytes:
        dx = x - center
        dy = y - center
        r = math.sqrt(dx * dx + dy * dy)
        value = 0
        if inner - feather <= r <= outer + feather:
            inner_alpha = min(1.0, max(0.0, (r - (inner - feather)) / (feather * 2)))
            outer_alpha = min(1.0, max(0.0, ((outer + feather) - r) / (feather * 2)))
            value = int(round(255 * min(inner_alpha, outer_alpha)))
        return bytes((value, value, value, 255 if value else 0))

    _write_png_rgba(path, size, size, pixel)


def _write_annulus_guide_png(path: Path, size: int, hex_color: str) -> None:
    red, green, blue = _rgb(hex_color)
    center = (size - 1) / 2.0
    inner = size * 0.370
    outer = size * 0.488
    feather = max(1.5, size * 0.006)

    def pixel(x: int, y: int) -> bytes:
        dx = x - center
        dy = y - center
        r = math.sqrt(dx * dx + dy * dy)
        value = 0.0
        if inner - feather <= r <= outer + feather:
            inner_alpha = min(1.0, max(0.0, (r - (inner - feather)) / (feather * 2)))
            outer_alpha = min(1.0, max(0.0, ((outer + feather) - r) / (feather * 2)))
            value = min(inner_alpha, outer_alpha)
        return bytes((red, green, blue, int(round(58 * value))))

    _write_png_rgba(path, size, size, pixel)


def _write_light_beam_png(path: Path, width: int, height: int, hex_color: str, slant: float) -> None:
    red, green, blue = _rgb(hex_color)

    def pixel(x: int, y: int) -> bytes:
        vertical = y / max(1, height - 1)
        center = width * (0.5 + (vertical - 0.5) * slant)
        spread = width * (0.11 + 0.24 * vertical)
        falloff = max(0.0, 1.0 - abs(x - center) / max(1.0, spread))
        intensity = falloff ** 1.65
        alpha = int(round(205 * intensity * (0.34 + 0.66 * (1.0 - vertical))))
        return bytes((red, green, blue, alpha))

    _write_png_rgba(path, width, height, pixel)


def _write_aurora_ribbon_png(path: Path, width: int, height: int, hex_color: str, peak_alpha: int = 120) -> None:
    """Generate a feathered organic aurora ribbon PNG with smooth Gaussian vertical/horizontal falloff."""
    red, green, blue = _rgb(hex_color)

    def pixel(x: int, y: int) -> bytes:
        if y == 0 or y == height - 1:
            return bytes((red, green, blue, 0))
        u = x / max(1, width - 1)
        v = y / max(1, height - 1)
        wave_center = 0.5 + 0.16 * math.sin(u * math.tau + 0.6) + 0.08 * math.cos(u * math.tau * 2.0)
        dist = (v - wave_center) / 0.22
        v_falloff = math.exp(-0.5 * dist * dist)
        edge_fade = max(0.0, math.sin(v * math.pi)) ** 1.5
        h_shimmer = 0.65 + 0.35 * (0.5 + 0.5 * math.sin(u * math.pi))
        alpha = int(round(max(0.0, min(255.0, peak_alpha * v_falloff * edge_fade * h_shimmer))))
        return bytes((red, green, blue, alpha))

    _write_png_rgba(path, width, height, pixel)


def _showvolume_color_expression(hex_color: str) -> str:
    red, green, blue = _rgb(hex_color)
    return f"{red}+{green}*256+{blue}*65536+255*16777216"


def _even_at_least_two(value: float) -> int:
    return max(2, int(round(value)) - (int(round(value)) % 2))


def _render_lyrics_composition(
    project: Project,
    master_wav: Path,
    output_path: Path,
    *,
    duration: float,
    width: int,
    height: int,
    time_offset: float = 0.0,
    audio_seek: float = 0.0,
    png_frame: bool = False,
    ass_path: Path | None = None,
) -> Path:
    """Shared real ffmpeg lyric-video renderer for MP4 export and cover-frame preview."""
    import subprocess

    style = karaoke_style_settings(project)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ass = ass_path or output_path.with_suffix(".ass")
    ass.write_text(build_karaoke_ass(project, duration, time_offset=time_offset), encoding="utf-8")
    filter_path = ffmpeg_filter_path(ass)
    c0, c1, c2 = KARAOKE_THEMES[str(style["background_theme"])]
    if style.get("primary_color_explicit"):
        c0 = _ffmpeg_hex(str(style["primary_color"]))
    duration = max(0.05, float(duration))
    duration_arg = f"{duration:.3f}"
    vertical = height > width
    gradient_width, gradient_height = (360, 640) if vertical else (640, 360)
    gradient = (
        f"gradients=s={gradient_width}x{gradient_height}:r=30:d={duration_arg}:c0={c0}:c1={c1}:c2={c2}:"
        f"nb_colors=3:x0=0:y0=0:x1={gradient_width}:y1={gradient_height}:speed={0.025 if style['background_motion'] else 0.00001}"
    )
    effect = str(style["background_effect"])
    motion = bool(style["background_motion"])
    accent = str(style["accent_color"])
    primary = str(style["primary_color"])
    accent_ffmpeg = _ffmpeg_hex(accent)

    background_filters: list[str] = []
    if effect == "texture":
        background_filters.extend(["noise=alls=5:allf=t+u", "vignette=PI/6"])
    elif effect == "grid":
        background_filters.extend([f"drawgrid=w={max(48, width // 16)}:h={max(48, width // 16)}:t=1:c=white@0.04", "vignette=PI/6"])
    elif effect in {"minimal_card", "vertical_card"}:
        ref_h = 1920.0 if vertical else 1080.0
        scale_h = height / ref_h
        card_w = int(width * (0.84 if vertical or effect == "vertical_card" else 0.70))
        card_h = _even_at_least_two(max(24, height * (0.15 if vertical or effect == "vertical_card" else 0.18)))
        card_x = (width - card_w) // 2
        if str(style["lyric_position"]) == "center":
            card_y = (height - card_h) // 2
        elif str(style["lyric_position"]) == "top":
            card_y = int(height * 0.13)
        else:
            bottom_margin = int(round((320 if vertical else 96) * scale_h))
            card_y = height - card_h - bottom_margin + int(round(18 * scale_h))
        min_pad = max(8, int(round(36 * scale_h)))
        card_y = max(min_pad, min(height - card_h - min_pad, card_y))
        accent_h = max(1, int(round(2 * scale_h)))
        if vertical or effect == "vertical_card":
            # Balanced ambient center framing panel so 9:16 vertical layouts avoid an empty dark void.
            center_w = int(width * 0.84)
            center_h = _even_at_least_two(height * 0.34)
            center_x = (width - center_w) // 2
            center_y = int(height * 0.30)
            background_filters.extend([
                f"drawbox=x={center_x}:y={center_y}:w={center_w}:h={center_h}:color={accent_ffmpeg}@0.07:t=fill",
                f"drawbox=x={center_x}:y={center_y}:w={center_w}:h={accent_h}:color={accent_ffmpeg}@0.38:t=fill",
                f"drawbox=x={center_x}:y={center_y + center_h - 1}:w={center_w}:h=1:color=0xFFFFFF@0.12:t=fill",
            ])
        background_filters.extend([
            f"drawbox=x={card_x}:y={card_y}:w={card_w}:h={card_h}:color=0x02050C@0.58:t=fill",
            f"drawbox=x={card_x}:y={card_y}:w={card_w}:h={accent_h}:color={accent_ffmpeg}@0.72:t=fill",
            f"drawbox=x={card_x}:y={card_y + card_h - 1}:w={card_w}:h=1:color=0xFFFFFF@0.16:t=fill",
            "noise=alls=2:allf=t+u",
            "vignette=PI/7",
        ])
    background_chain = (
        f"[0:v]scale={width}:{height}:flags=bilinear,format=rgba"
        + ("," + ",".join(background_filters) if background_filters else "")
        + "[bg]"
    )

    with tempfile.TemporaryDirectory(prefix="bdf-studio-lyrics-assets-") as asset_temporary:
        asset_dir = Path(asset_temporary)
        filter_chains = [background_chain]
        composite = "[bg]"
        extra_inputs: list[str] = []
        extra_input_count = 0

        def add_input(arguments: list[str]) -> int:
            nonlocal extra_input_count
            index = 2 + extra_input_count
            extra_inputs.extend(arguments)
            extra_input_count += 1
            return index

        def add_scene_layer(layer_width: int, layer_height: int, hex_color: str, opacity: float) -> str:
            input_index = add_input(["-f", "lavfi", "-i", f"color=c={hex_color}:s={layer_width}x{layer_height}:r=30:d={duration_arg}"])
            label = f"scene{input_index}"
            alpha = max(0.0, min(1.0, float(opacity)))
            filter_chains.append(f"[{input_index}:v]format=rgba,colorchannelmixer=aa={alpha:.3f}[{label}]")
            return label

        visualizer = str(style["visualizer"])
        audio_use_count = (5 if effect == "stage_pulse" else 0) + (1 if effect == "vinyl" else 0)
        if audio_use_count > 1:
            labels = "".join(f"[va{index}]" for index in range(audio_use_count))
            filter_chains.append(f"[1:a]asplit={audio_use_count}{labels}")
        audio_cursor = 0

        def next_audio_input() -> str:
            nonlocal audio_cursor
            if audio_use_count == 1:
                return "1:a"
            label = f"va{audio_cursor}"
            audio_cursor += 1
            return label

        if effect == "stage":
            beam_w = max(40, int(width * 0.24))
            beam1_asset = asset_dir / "bdf-studio-stage-beam-1.png"
            beam2_asset = asset_dir / "bdf-studio-stage-beam-2.png"
            _write_light_beam_png(beam1_asset, 256, 512, "#67D8FF", 0.30)
            _write_light_beam_png(beam2_asset, 256, 512, "#FFB36B", -0.26)
            b1_in = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(beam1_asset)])
            b2_in = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(beam2_asset)])
            first_x = rf"'mod(t*135\,{width + beam_w})-{beam_w}'" if motion else str(int(width * 0.14))
            second_x = rf"'{width}-mod(t*102\,{width + beam_w})+{beam_w // 2}'" if motion else str(int(width * 0.66))
            filter_chains.extend([
                f"[{b1_in}:v]scale={beam_w}x{height},format=rgba,colorchannelmixer=aa=0.52[stagebeam1]",
                f"[{b2_in}:v]scale={beam_w}x{height},format=rgba,colorchannelmixer=aa=0.42[stagebeam2]",
                f"{composite}[stagebeam1]overlay=x={first_x}:y=0:format=auto[stagea]",
                f"[stagea][stagebeam2]overlay=x={second_x}:y=0:format=auto[stageb]",
                "[stageb]noise=alls=3:allf=t+u,vignette=PI/5.5[scenebg]",
            ])
            composite = "[scenebg]"
        elif effect == "aurora":
            sy = height / 1080.0
            rib1 = asset_dir / "bdf-studio-aurora-1.png"
            rib2 = asset_dir / "bdf-studio-aurora-2.png"
            rib3 = asset_dir / "bdf-studio-aurora-3.png"
            _write_aurora_ribbon_png(rib1, 320, 128, "#42FFC8", 125)
            _write_aurora_ribbon_png(rib2, 320, 128, "#7AA8FF", 110)
            _write_aurora_ribbon_png(rib3, 320, 128, "#D77AFF", 95)
            r1_in = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(rib1)])
            r2_in = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(rib2)])
            r3_in = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(rib3)])
            h1 = max(36, int(240 * sy))
            h2 = max(32, int(210 * sy))
            h3 = max(28, int(185 * sy))
            first_y = f"'{int(190 * sy)}+{int(85 * sy)}*sin(t*0.52)'" if motion else str(int(215 * sy))
            second_y = f"'{int(365 * sy)}+{int(110 * sy)}*sin(t*0.37+1.8)'" if motion else str(int(390 * sy))
            third_y = f"'{int(535 * sy)}+{int(95 * sy)}*sin(t*0.44+3.4)'" if motion else str(int(545 * sy))
            filter_chains.extend([
                f"[{r1_in}:v]scale={width}x{h1}:flags=bilinear,format=rgba[aurora1]",
                f"[{r2_in}:v]scale={width}x{h2}:flags=bilinear,format=rgba[aurora2]",
                f"[{r3_in}:v]scale={width}x{h3}:flags=bilinear,format=rgba[aurora3]",
                f"{composite}[aurora1]overlay=x=0:y={first_y}:format=auto[auroraa]",
                f"[auroraa][aurora2]overlay=x=0:y={second_y}:format=auto[aurorab]",
                f"[aurorab][aurora3]overlay=x=0:y={third_y}:format=auto[aurorac]",
                "[aurorac]noise=alls=2:allf=t+u,vignette=PI/6[scenebg]",
            ])
            composite = "[scenebg]"
        elif effect == "broadcast":
            scan = add_scene_layer(width, max(4, int(height * 6 / 1080)), "0xFFFFFF", 0.20)
            scan_y = rf"'mod(t*96\,{height + 80})-40'" if motion else str(int(height * 520 / 1080))
            filter_chains.extend([
                f"{composite}drawbox=x=0:y=0:w={width}:h={int(height * 64 / 1080)}:color=black@0.28:t=fill,drawbox=x=0:y={height - int(height * 64 / 1080)}:w={width}:h={int(height * 64 / 1080)}:color=black@0.28:t=fill,drawgrid=w={max(64, width // 12)}:h={max(64, width // 12)}:t=1:c=white@0.018[broadcastbase]",
                f"[broadcastbase][{scan}]overlay=x=0:y={scan_y}:format=auto,noise=alls=2:allf=t+u[scenebg]",
            ])
            composite = "[scenebg]"
        elif effect == "vinyl":
            vinyl_layout = karaoke_vinyl_layout(width, height)
            ring_size = vinyl_layout["ring_size"]
            vinyl_size = vinyl_layout["vinyl_size"]
            ring_x = vinyl_layout["ring_x"]
            ring_y = vinyl_layout["ring_y"]
            vinyl_x = vinyl_layout["vinyl_x"]
            vinyl_y = vinyl_layout["vinyl_y"]
            vinyl_asset = asset_dir / "bdf-studio-generated-vinyl.png"
            mask_asset = asset_dir / "bdf-studio-generated-spectrum-mask.png"
            guide_asset = asset_dir / "bdf-studio-generated-spectrum-guide.png"
            _write_vinyl_png(vinyl_asset, 512, accent, primary)
            _write_annulus_mask_png(mask_asset, 512)
            _write_annulus_guide_png(guide_asset, 512, accent)
            vinyl_input = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(vinyl_asset)])
            mask_input = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(mask_asset)])
            guide_input = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(guide_asset)])
            spectrum_audio = next_audio_input()
            polar_expr_u = "mod(abs(atan2(Y-100,X-100))/PI*179,179)"
            polar_expr_v = "63-(hypot(X-100,Y-100)-74)/24*62"
            polar_cond = "between(hypot(X-100,Y-100),74,98)"
            filter_chains.extend([
                (
                    f"[{spectrum_audio}]showfreqs=s=180x64:mode=bar:ascale=sqrt:fscale=log:colors={accent_ffmpeg}|{accent_ffmpeg}:cmode=combined,"
                    f"format=rgb24,pad=200:200:0:0:black,"
                    f"geq="
                    f"r='if({polar_cond},r({polar_expr_u},{polar_expr_v}),0)':"
                    f"g='if({polar_cond},g({polar_expr_u},{polar_expr_v}),0)':"
                    f"b='if({polar_cond},b({polar_expr_u},{polar_expr_v}),0)',"
                    f"scale={ring_size}x{ring_size}:flags=bilinear,format=rgb24[vinylradial_rgb]"
                ),
                f"[{mask_input}:v]scale={ring_size}x{ring_size},format=gray,format=rgb24[vinylmask]",
                "[vinylradial_rgb][vinylmask]blend=all_mode=multiply,format=rgba,colorkey=0x000000:0.018:0.0,colorchannelmixer=aa=0.92[vinylradial]",
                f"[{guide_input}:v]scale={ring_size}x{ring_size},format=rgba[spectrumguide]",
                f"[{vinyl_input}:v]format=rgba,scale={vinyl_size}x{vinyl_size}{f',rotate=a=t*0.85:ow={vinyl_size}:oh={vinyl_size}:c=none' if motion else ''}[vinylspin]",
                f"{composite}[spectrumguide]overlay=x={ring_x}:y={ring_y}:format=auto:eof_action=pass[vinylguidebase]",
                f"[vinylguidebase][vinylradial]overlay=x={ring_x}:y={ring_y}:format=auto:eof_action=pass[vinylbase]",
                f"[vinylbase][vinylspin]overlay=x={vinyl_x}:y={vinyl_y}:format=auto:eof_action=pass[scenebg]",
            ])
            composite = "[scenebg]"
        elif effect == "stage_pulse":
            scale_h = height / 1080.0
            scale_w = width / 1920.0
            beam_width = max(32, int(width * 0.18))
            beam_a_asset = asset_dir / "bdf-studio-generated-beam-a.png"
            beam_b_asset = asset_dir / "bdf-studio-generated-beam-b.png"
            _write_light_beam_png(beam_a_asset, 256, 768, accent, 0.34)
            _write_light_beam_png(beam_b_asset, 256, 768, "#FFFFFF", -0.30)
            beam_a_input = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(beam_a_asset)])
            beam_b_input = add_input(["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(beam_b_asset)])
            first_x = rf"'mod(t*138+170\,{width + beam_width + 80})-{beam_width}'" if motion else str(int(width * 0.15))
            second_x = rf"'{width}-mod(t*104+330\,{width + beam_width + 70})+{beam_width // 2}'" if motion else str(int(width * 0.67))
            floor_glow_h = max(12, int(height * 0.055))
            filter_chains.extend([
                f"[{beam_a_input}:v]scale={beam_width}x{height},format=rgba,colorchannelmixer=aa=0.58[pulsebeamimg_a]",
                f"[{beam_b_input}:v]scale={beam_width}x{height},format=rgba,colorchannelmixer=aa=0.38[pulsebeamimg_b]",
                f"{composite}[pulsebeamimg_a]overlay=x={first_x}:y=0:format=auto[pulsebeam_a]",
                f"[pulsebeam_a][pulsebeamimg_b]overlay=x={second_x}:y=0:format=auto[pulsebeam_b]",
                f"[pulsebeam_b]drawbox=x=0:y={height - floor_glow_h}:w={width}:h={floor_glow_h}:color={accent_ffmpeg}@0.09:t=fill,noise=alls=2:allf=t+u,vignette=PI/5.8[pulsestage]",
            ])
            composite = "[pulsestage]"
            pulse_a = next_audio_input()
            pulse_b = next_audio_input()
            pulse_c = next_audio_input()
            pulse_d = next_audio_input()
            pulse_e = next_audio_input()
            wave_height = _even_at_least_two(max(24, height * 0.18))
            freq_height = _even_at_least_two(max(26, height * 0.20))
            meter_width = _even_at_least_two(max(64, width * 0.36))
            meter_height = _even_at_least_two(max(6, int(round(12 * scale_h))))
            meter_color = _showvolume_color_expression(accent)
            energy_width = _even_at_least_two(max(12, int(width * 0.032)))
            energy_height = _even_at_least_two(max(44, int(height * 0.42)))
            blur_sigma = max(4, int(round(12 * min(scale_w, scale_h))))
            white_meter = _showvolume_color_expression("#FFFFFF")
            filter_chains.extend([
                f"[{pulse_a}]showwaves=s={width}x{wave_height}:mode=p2p:rate=30:colors={accent_ffmpeg}|{accent_ffmpeg}:scale=sqrt:draw=full,format=rgba,colorkey=0x000000:0.01:0.0,colorchannelmixer=aa=0.58[pulsewave]",
                f"[{pulse_b}]showfreqs=s={width}x{freq_height}:mode=line:ascale=sqrt:fscale=log:colors={accent_ffmpeg}|{accent_ffmpeg}:cmode=combined,format=rgba,colorkey=0x000000:0.01:0.0,colorchannelmixer=aa=0.62[pulsefreq]",
                f"[{pulse_c}]showvolume=w={meter_width}:h={meter_height}:r=30:b=0:t=0:v=0:m=r:p=0:ds=log:c={meter_color},format=rgba,colorkey=0x000000:0.01:0.0,gblur=sigma=1.5,colorchannelmixer=aa=0.42[pulsemeter]",
                f"[{pulse_d}]showvolume=w=80:h={energy_height}:r=30:b=0:t=0:v=0:m=r:p=0:ds=log:o=v:c={meter_color},scale={energy_width}x{energy_height},format=rgba,colorkey=0x000000:0.01:0.0,gblur=sigma={blur_sigma},colorchannelmixer=aa=0.14[pulseenergy_a]",
                f"[{pulse_e}]showvolume=w=80:h={energy_height}:r=30:b=0:t=0:v=0:m=r:p=0:ds=log:o=v:c={white_meter},scale={energy_width}x{energy_height},format=rgba,colorkey=0x000000:0.01:0.0,gblur=sigma={blur_sigma + 2},colorchannelmixer=aa=0.10[pulseenergy_b]",
                f"{composite}[pulseenergy_a]overlay={int(width * 0.10)}:{int(height * 0.28)}:format=auto:eof_action=pass[pulseenergybase_a]",
                f"[pulseenergybase_a][pulseenergy_b]overlay={width - int(width * 0.10) - energy_width}:{int(height * 0.28)}:format=auto:eof_action=pass[pulseenergybase]",
                f"[pulseenergybase][pulsewave]overlay=0:{int(height * 0.60)}:format=auto:eof_action=pass[pulselayer_a]",
                f"[pulselayer_a][pulsefreq]overlay=0:{int(height * 0.25)}:format=auto:eof_action=pass[pulselayer_b]",
                f"[pulselayer_b][pulsemeter]overlay={(width - meter_width) // 2}:{int(height * 0.085)}:format=auto:eof_action=pass[scenebg]",
            ])
            composite = "[scenebg]"

        if visualizer != "off":
            ref_h = 1920.0 if vertical else 1080.0
            height_px = _even_at_least_two(max(24, int(style["visualizer_height"]) * (height / ref_h)))
            color = "0x" + str(style["visualizer_color"])[1:]
            opacity = float(style["visualizer_opacity"])
            # Decode a second copy of the master for the visual filter. Sharing the
            # output-audio input couples the visualization stream to the mapped audio
            # path and was an FFmpeg resource/EOF failure mode on large lyric videos.
            visualizer_input_args: list[str] = []
            if audio_seek > 0:
                visualizer_input_args.extend(["-ss", f"{audio_seek:.3f}"])
            visualizer_input_args.extend(["-t", duration_arg, "-protocol_whitelist", "file,pipe", "-i", str(master_wav)])
            visualizer_input_index = add_input(visualizer_input_args)
            viz_audio = f"{visualizer_input_index}:a"
            if visualizer == "waveform":
                source = f"showwaves=s={width}x{height_px}:mode=cline:rate=30:colors={color}|{color}:scale=sqrt:draw=full"
            else:
                source = f"showfreqs=s={width}x{height_px}:mode=bar:ascale=sqrt:fscale=log:colors={color}|{color}:cmode=combined"
            filter_chains.append(
                f"[{viz_audio}]{source},format=rgba,colorkey=0x000000:0.01:0.0,colorchannelmixer=aa={opacity:.2f}[visualizer]"
            )
            if style["visualizer_position"] == "top":
                overlay_y = int(height * (0.14 if vertical else 0.068))
            elif style["visualizer_position"] == "center":
                overlay_y = (height - height_px) // 2
            else:
                overlay_y = height - height_px - int(height * (0.08 if vertical else 0.068))
            filter_chains.append(
                f"{composite}[visualizer]overlay=0:{overlay_y}:format=auto:eof_action=pass[scene]"
            )
            composite = "[scene]"
        filter_chains.append(f"{composite}subtitles={filter_path},format=yuv420p[vout]")

        cmd = [
            "ffmpeg", "-y", "-nostdin",
            "-t", duration_arg, "-f", "lavfi", "-i", gradient,
        ]
        if audio_seek > 0:
            cmd.extend(["-ss", f"{audio_seek:.3f}", "-t", duration_arg, "-protocol_whitelist", "file,pipe", "-i", str(master_wav)])
        else:
            cmd.extend(["-protocol_whitelist", "file,pipe", "-i", str(master_wav)])
        cmd.extend(extra_inputs)
        cmd.extend([
            "-t", duration_arg,
            "-filter_complex", ";".join(filter_chains),
        ])
        staged = output_path.parent / f".{output_path.stem}.{uuid.uuid4().hex[:8]}{output_path.suffix}"
        if png_frame:
            frame_time = min(0.22, max(0.0, duration * 0.45))
            cmd.extend([
                "-ss", f"{frame_time:.3f}",
                "-map", "[vout]",
                "-frames:v", "1",
                "-q:v", "2",
                str(staged),
            ])
        else:
            cmd.extend([
                "-map", "[vout]", "-map", "1:a",
                "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart",
                "-metadata", f"title={project.title}",
                str(staged),
            ])
        try:
            try:
                subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, **subprocess_no_window_kwargs())
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
                detail = ""
                if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                    detail = " ffmpeg stderr tail:\n" + str(exc.stderr)[-2000:]
                kind = "cover-frame render" if png_frame else "MP4 export"
                raise RuntimeError(f"ffmpeg lyric-video {kind} failed; {ffmpeg_install_hint('libx264/libass')}{detail}") from exc
            atomic_replace(staged, output_path)
        finally:
            staged.unlink(missing_ok=True)
    return output_path


def _audio_duration_and_frames(path: Path) -> tuple[float, int]:
    """Read audio duration and frame count from file headers without decoding full PCM."""
    try:
        info = sf.info(str(path))
        frames = int(info.frames)
        sample_rate = int(info.samplerate)
        return (frames / float(sample_rate) if sample_rate > 0 else 0.0), frames
    except Exception:
        audio, sample_rate = read_audio(path)
        return (len(audio) / float(sample_rate) if sample_rate > 0 else 0.0), len(audio)


def export_lyrics_video(project: Project, master_wav: Path, output_path: Path) -> Path:
    """Render a subtitle-burned karaoke lyric video with timed lyric sweeps."""
    duration, _frames = _audio_duration_and_frames(master_wav)
    width, height = karaoke_video_geometry(project)
    return _render_lyrics_composition(project, master_wav, output_path, duration=duration, width=width, height=height)


def render_lyrics_cover_frame(project: Project, master_wav: Path, output_path: Path, master_start_seconds: float | None = None) -> Path:
    """Render one real low-resolution cover PNG through the lyric-video composition path.

    The preview starts at the first sung phrase when one exists so the static frame is
    representative rather than a blank opening gradient. It remains a bounded preview,
    not a full-quality export.
    """
    duration, frames = _audio_duration_and_frames(master_wav)
    if frames == 0:
        with tempfile.TemporaryDirectory(prefix="bdf-studio-cover-silence-") as temporary:
            silent = Path(temporary) / "silent-master.wav"
            write_wav(silent, np.zeros(int(48000 * 0.9), dtype=np.float32), 48000)
            return render_lyrics_cover_frame(project, silent, output_path, master_start_seconds=master_start_seconds)
    if master_start_seconds is None:
        phrases = karaoke_lyric_phrases(project)
        first_lyric_start = min((phrase[0][0] for _track_id, phrase in phrases), default=0.0)
        audio_seek = max(0.0, min(first_lyric_start, max(0.0, duration - 0.05)))
        time_offset = audio_seek
    else:
        audio_seek = 0.0
        time_offset = max(0.0, float(master_start_seconds))
    segment = min(0.68, max(0.28, duration - audio_seek))
    full_width, full_height = karaoke_video_geometry(project)
    if full_height > full_width:
        width, height = 270, 480
    else:
        width, height = 480, 270
    with tempfile.TemporaryDirectory(prefix="bdf-studio-cover-ass-") as temporary:
        ass = Path(temporary) / "cover.ass"
        return _render_lyrics_composition(
            project,
            master_wav,
            output_path,
            duration=segment,
            width=width,
            height=height,
            time_offset=time_offset,
            audio_seek=audio_seek,
            png_frame=True,
            ass_path=ass,
        )


def export_lyrics_video_master(project: Project, output_path: Path) -> Path:
    """Render a karaoke MP4 directly from the project master for CLI/MCP export atoms."""
    with tempfile.TemporaryDirectory(prefix="bdf_studio_mp4_") as temporary:
        master = Path(temporary) / "master.wav"
        export_master_wav(project, master)
        return export_lyrics_video(project, master, output_path)
