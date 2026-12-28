from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
import uuid
import zipfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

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
from bdf_studio.core.freeze import frozen_track_is_fresh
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
