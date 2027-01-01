from __future__ import annotations

import json
import math
import subprocess
from collections.abc import Iterable
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample, resample_poly

from bdf_studio.core.platform_utils import (
    ffmpeg_filter_path,
    ffmpeg_install_hint,
    subprocess_no_window_kwargs,
)

TARGET_LUFS = -14.0
TRUE_PEAK_CEILING_DBTP = -1.0
# Upper bound for one fully decoded float32 buffer (about 70 minutes of 48 kHz stereo).
# A small low-bitrate file can expand to many gigabytes, so this is checked before decoding.
MAX_DECODED_AUDIO_BYTES = 1536 * 1024 * 1024
# libsndfile reports 2**63 - 1 frames for streams that never recorded their length (piped FLAC).
_UNKNOWN_FRAMES = 2**62


class AudioTooLargeError(ValueError):
    """Decoding the file would need more memory than the loader allows."""


def _max_decoded_frames(channels: int) -> int:
    return MAX_DECODED_AUDIO_BYTES // (max(1, channels) * 4)


def check_decode_budget(path: Path, frames: float, sample_rate: int, channels: int) -> None:
    """Raise AudioTooLargeError when `frames` x `channels` of float32 would exceed the budget."""
    if frames >= _UNKNOWN_FRAMES or frames <= _max_decoded_frames(channels):
        return
    needed_mb = frames * max(1, channels) * 4 / (1024 * 1024)
    minutes = frames / max(1, sample_rate) / 60.0
    raise AudioTooLargeError(
        f"audio file {Path(path).name} is too large to load: about {minutes:.0f} min of {channels}-channel "
        f"{sample_rate} Hz audio needs {needed_mb:.0f} MB in memory "
        f"(limit {MAX_DECODED_AUDIO_BYTES // (1024 * 1024)} MB); split or trim the file and retry"
    )


def check_audio_file_budget(path: Path) -> None:
    """Header-only budget check for callers that decode with soundfile themselves."""
    try:
        info = sf.info(str(path))
    except Exception:
        return  # not readable by libsndfile: the caller's own decode reports that
    check_decode_budget(path, info.frames, info.samplerate, info.channels)


def _ensure_finite_samples(samples: np.ndarray) -> np.ndarray:
    arr = np.asarray(samples)
    if arr.size and not np.isfinite(arr).all():
        raise ValueError("Audio buffer contains non-finite samples")
    return arr


def dbfs(samples: np.ndarray) -> float:
    arr = _ensure_finite_samples(samples)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    return -120.0 if peak <= 1e-12 else 20.0 * math.log10(peak)


def _iter_true_peak_chunks(samples: np.ndarray, oversample: int = 4, chunk_frames: int = 500_000):
    """Yield (start, end, per_frame_true_peak) over bounded chunks using polyphase oversampling."""
    x = np.asarray(samples, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    elif x.ndim > 2:
        x = x.reshape(x.shape[0], -1)
    total = len(x)
    if total == 0 or x.shape[1] == 0:
        return
    factor = int(oversample)
    if factor <= 1:
        for start in range(0, total, chunk_frames):
            end = min(total, start + chunk_frames)
            yield start, end, np.max(np.abs(x[start:end]), axis=1)
        return
    overlap = 32
    for start in range(0, total, chunk_frames):
        end = min(total, start + chunk_frames)
        lo = max(0, start - overlap)
        hi = min(total, end + overlap)
        chunk = x[lo:hi]
        upsampled = resample_poly(chunk, factor, 1, axis=0)
        head = (start - lo) * factor
        count = (end - start) * factor
        sub = upsampled[head : head + count]
        os_peak = np.max(np.abs(sub).reshape(end - start, factor, x.shape[1]), axis=(1, 2))
        if (start == 0 or end == total) and len(chunk) >= 2:
            # libswresample / ffmpeg ebur128 uses odd-symmetric boundary reflection, which
            # can produce higher Gibbs overshoot on abrupt high-frequency edges (e.g. fs/4).
            edge_pad = min(overlap, len(chunk) - 1)
            reflected = np.pad(chunk, ((edge_pad, edge_pad), (0, 0)), mode="reflect")
            up_ref = resample_poly(reflected, factor, 1, axis=0)
            ref_head = (edge_pad + (start - lo)) * factor
            ref_sub = up_ref[ref_head : ref_head + count]
            ref_peak = np.max(np.abs(ref_sub).reshape(end - start, factor, x.shape[1]), axis=(1, 2))
            os_peak = np.maximum(os_peak, ref_peak)
        sample_peak = np.max(np.abs(x[start:end]), axis=1)
        yield start, end, np.maximum(sample_peak, os_peak)


def true_peak_per_sample(samples: np.ndarray, oversample: int = 4) -> np.ndarray:
    """Return the per-frame 4x oversampled true-peak amplitude envelope."""
    arr = _ensure_finite_samples(samples)
    if arr.size == 0 or len(arr) == 0:
        return np.zeros(0, dtype=np.float64)
    out = np.empty(len(arr), dtype=np.float64)
    for start, end, chunk_peak in _iter_true_peak_chunks(arr, oversample=oversample):
        out[start:end] = chunk_peak
    return out


def true_peak_db(samples: np.ndarray, sample_rate: int, oversample: int = 4) -> float:
    del sample_rate
    arr = _ensure_finite_samples(samples)
    if arr.size == 0:
        return -120.0
    peak = 0.0
    for _start, _end, chunk_peak in _iter_true_peak_chunks(arr, oversample=oversample):
        if len(chunk_peak):
            peak = max(peak, float(np.max(chunk_peak)))
    return -120.0 if peak <= 1e-12 else 20.0 * math.log10(peak)


def rms_dbfs(samples: np.ndarray) -> float:
    arr = _ensure_finite_samples(samples)
    if arr.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(arr))))
    return -120.0 if rms <= 1e-12 else 20.0 * math.log10(rms)


def integrated_loudness_lufs(samples: np.ndarray, sample_rate: int) -> float:
    arr = _ensure_finite_samples(samples)
    if arr.size == 0:
        return -120.0 - 0.691
    try:
        import pyloudnorm as pyln  # type: ignore

        meter = pyln.Meter(sample_rate)
        return float(meter.integrated_loudness(arr))
    except Exception:
        # Fallback is explicitly approximate RMS-based loudness. Production exports use
        # ffmpeg loudnorm when present; this path keeps local validation operational.
        return rms_dbfs(arr) - 0.691


def normalize_loudness(samples: np.ndarray, sample_rate: int, target_lufs: float = TARGET_LUFS) -> np.ndarray:
    data = np.asarray(samples)
    if not np.isfinite(data).all():
        raise ValueError("cannot loudness-normalize non-finite audio")
    if data.size == 0 or not np.any(data != 0):
        return np.asarray(data, dtype=np.float32)
    loudness = integrated_loudness_lufs(data, sample_rate)
    gain_db = target_lufs - loudness
    if not math.isfinite(gain_db):
        return np.asarray(data, dtype=np.float32)
    gained = data * (10.0 ** (gain_db / 20.0))
    peak = true_peak_db(gained, sample_rate)
    if peak > TRUE_PEAK_CEILING_DBTP:
        gained *= 10.0 ** ((TRUE_PEAK_CEILING_DBTP - peak) / 20.0)
    out = np.asarray(gained, dtype=np.float32)
    post_peak = true_peak_db(out, sample_rate)
    if post_peak > TRUE_PEAK_CEILING_DBTP:
        out = np.asarray(out.astype(np.float64) * (10.0 ** ((TRUE_PEAK_CEILING_DBTP - post_peak - 1e-5) / 20.0)), dtype=np.float32)
    return out


def _read_audio_with_ffmpeg(path: Path) -> tuple[np.ndarray, int]:
    probe = subprocess.run(
        [
            "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-print_format", "json",
            "-show_entries", "stream=codec_type,sample_rate,channels,duration:format=duration", str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
        **subprocess_no_window_kwargs(),
    )
    if probe.returncode != 0:
        raise ValueError((probe.stderr or "ffprobe failed").strip())
    payload = json.loads(probe.stdout or "{}")
    stream = next((item for item in payload.get("streams") or [] if item.get("codec_type") == "audio"), None)
    sample_rate = int(stream.get("sample_rate") or 0) if stream else 0
    channels = int(stream.get("channels") or 0) if stream else 0
    if not stream or sample_rate <= 0 or channels <= 0:
        raise ValueError("audio file has no decodable audio stream")
    for raw_duration in (stream.get("duration"), (payload.get("format") or {}).get("duration")):
        try:
            duration = float(raw_duration)
        except (TypeError, ValueError):
            continue
        if math.isfinite(duration) and duration > 0:
            check_decode_budget(path, duration * sample_rate, sample_rate, channels)
            break
    # Container durations can be missing (browser recordings) or wrong, so ffmpeg output is
    # also cut off one second past the budget and the decoded length is checked again.
    cutoff_seconds = _max_decoded_frames(channels) / sample_rate + 1.0
    decoded = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-i", str(path), "-vn", "-map", "0:a:0",
            "-t", f"{cutoff_seconds:.3f}", "-f", "f32le", "-acodec", "pcm_f32le", "-ac", str(channels), "-",
        ],
        capture_output=True,
        timeout=120,
        check=False,
        **subprocess_no_window_kwargs(),
    )
    if decoded.returncode != 0 or not decoded.stdout:
        raise ValueError((decoded.stderr or b"ffmpeg could not decode audio").decode("utf-8", "replace").strip())
    flat = np.frombuffer(decoded.stdout, dtype="<f4")
    frames = flat.size // channels
    if frames <= 0:
        raise ValueError("audio file has no decoded samples")
    check_decode_budget(path, frames, sample_rate, channels)
    return np.asarray(flat[:frames * channels].reshape(frames, channels), dtype=np.float32), sample_rate


def read_audio(path: Path) -> tuple[np.ndarray, int]:
    try:
        info = sf.info(str(path))
        if info.frames >= _UNKNOWN_FRAMES:
            raise RuntimeError("stream does not record its length")  # ffmpeg output is bounded
        check_decode_budget(path, info.frames, info.samplerate, info.channels)
        # float32 directly: the soundfile default (float64) needs three times the memory.
        data, sr = sf.read(str(path), always_2d=True, dtype="float32")
        return np.asarray(data, dtype=np.float32), int(sr)
    except AudioTooLargeError:
        raise
    except Exception as soundfile_error:
        try:
            return _read_audio_with_ffmpeg(path)
        except AudioTooLargeError:
            raise
        except Exception as ffmpeg_error:
            raise ValueError(f"unsupported or invalid audio file {path}: {soundfile_error}; {ffmpeg_error}") from ffmpeg_error


def write_wav(path: Path, samples: np.ndarray, sample_rate: int, normalize: bool = True, subtype: str = "PCM_24") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = normalize_loudness(samples, sample_rate) if normalize else samples
    sf.write(str(path), data, sample_rate, subtype=subtype)


def downmix_to_stereo(data: np.ndarray) -> np.ndarray:
    """Fold mono, stereo, or multichannel PCM down to energy-balanced 2-channel stereo."""
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 1:
        return arr[:, None].repeat(2, axis=1)
    channels = arr.shape[1]
    if channels == 0:
        raise ValueError("audio buffer must have at least one channel")
    if channels == 1:
        return arr.repeat(2, axis=1)
    if channels == 2:
        return arr
    if channels == 4:
        # Quad (FL, FR, RL, RR) energy-balanced fold-down.
        scale = math.sqrt(0.5)
        left = (arr[:, 0] + arr[:, 2]) * scale
        right = (arr[:, 1] + arr[:, 3]) * scale
        return np.stack([left, right], axis=1).astype(np.float32, copy=False)
    if channels == 6:
        # 5.1 (FL, FR, C, LFE, SL, SR) fold-down preserving all channels.
        c_gain = math.sqrt(0.5)
        lfe_gain = 0.5
        norm = 1.0 / (1.0 + c_gain)
        left = (arr[:, 0] + c_gain * (arr[:, 2] + arr[:, 4]) + lfe_gain * arr[:, 3]) * norm
        right = (arr[:, 1] + c_gain * (arr[:, 2] + arr[:, 5]) + lfe_gain * arr[:, 3]) * norm
        return np.stack([left, right], axis=1).astype(np.float32, copy=False)
    # Generic N-channel fold-down: even channels -> L, odd channels -> R, center/odd trailing channel -> both.
    left = np.zeros(len(arr), dtype=np.float64)
    right = np.zeros(len(arr), dtype=np.float64)
    left_count = 0
    right_count = 0
    pair_end = channels - (channels % 2)
    for ch in range(0, pair_end, 2):
        left += arr[:, ch]
        right += arr[:, ch + 1]
        left_count += 1
        right_count += 1
    if channels % 2 == 1:
        extra = arr[:, channels - 1] * math.sqrt(0.5)
        left += extra
        right += extra
        left_count += 1
        right_count += 1
    left /= math.sqrt(max(1, left_count))
    right /= math.sqrt(max(1, right_count))
    return np.stack([left, right], axis=1).astype(np.float32, copy=False)


_GENERATED_PROXY_PREFIXES = ("clipproc_", "freeze-", "bounce-")


def superseded_generated_wav_candidate(
    project: object | None,
    candidate_path: str | None,
    managed_dir: Path | None = None,
) -> Path | None:
    """Return the resolved path when it is a deletable, unreferenced generated WAV proxy."""
    if not candidate_path:
        return None
    try:
        candidate = Path(str(candidate_path))
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        resolved = candidate.resolve()
    except OSError:
        return None
    name = resolved.name
    if not (name.lower().endswith(".wav") and name.startswith(_GENERATED_PROXY_PREFIXES)):
        return None
    if managed_dir is not None:
        try:
            if not resolved.is_relative_to(managed_dir.resolve()):
                return None
        except OSError:
            return None
    if not resolved.exists() or not resolved.is_file():
        return None
    if project is not None:
        referenced: set[Path] = set()
        for track in getattr(project, "tracks", []) or []:
            for attr in ("render_path", "reference_voice_path"):
                val = getattr(track, attr, None)
                if val:
                    try:
                        p = Path(str(val))
                        referenced.add((p if p.is_absolute() else Path.cwd() / p).resolve())
                    except OSError:
                        pass
            frozen = getattr(track, "frozen", None)
            if frozen is not None and getattr(frozen, "audio_path", None):
                try:
                    p = Path(str(frozen.audio_path))
                    referenced.add((p if p.is_absolute() else Path.cwd() / p).resolve())
                except OSError:
                    pass
            for uv in getattr(track, "unison_voices", []) or []:
                val = getattr(uv, "reference_voice_path", None)
                if val:
                    try:
                        p = Path(str(val))
                        referenced.add((p if p.is_absolute() else Path.cwd() / p).resolve())
                    except OSError:
                        pass
            for vclip in getattr(track, "vocal_clips", []) or []:
                val = getattr(vclip, "render_path", None)
                if val:
                    try:
                        p = Path(str(val))
                        referenced.add((p if p.is_absolute() else Path.cwd() / p).resolve())
                    except OSError:
                        pass
            for clip in getattr(track, "clips", []) or []:
                for raw in (getattr(clip, "path", None), (getattr(clip, "warp_source", None) or {}).get("path")):
                    if raw:
                        try:
                            p = Path(str(raw))
                            referenced.add((p if p.is_absolute() else Path.cwd() / p).resolve())
                        except OSError:
                            pass
        if resolved in referenced:
            return None
    return resolved


def cleanup_superseded_generated_wav(
    project: object | None,
    candidate_path: str | None,
    managed_dir: Path | None = None,
) -> bool:
    """Safely delete an unreferenced generated warp/process/freeze/bounce proxy WAV.

    Never deletes user-uploaded source audio or any file still referenced by any
    clip, warp_source snapshot, frozen cache, or render_path in the project.
    """
    resolved = superseded_generated_wav_candidate(project, candidate_path, managed_dir)
    if resolved is None:
        return False
    try:
        resolved.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def cleanup_or_defer_superseded_generated_wav(
    project: object | None,
    candidate_path: str | None,
    managed_dir: Path | None = None,
    defer_cleanup: object | None = None,
) -> None:
    """Undo-safe cleanup: hand deletable superseded proxy WAVs to defer_cleanup when provided."""
    if defer_cleanup is not None:
        candidate = superseded_generated_wav_candidate(project, candidate_path, managed_dir)
        if candidate is not None:
            defer_cleanup(candidate)  # type: ignore[operator]
            return
    cleanup_superseded_generated_wav(project, candidate_path, managed_dir)

def mix_tracks(
    buffers: Iterable[tuple[np.ndarray, int]],
    sample_rate: int = 48000,
    *,
    prevent_clipping: bool = True,
) -> np.ndarray:
    arrays = []
    max_len = 0
    for data, sr in buffers:
        if sr != sample_rate:
            data = resample_linear(data, sr, sample_rate)
        arrays.append(data)
        max_len = max(max_len, len(data))
    if not arrays:
        return np.zeros((0, 2), dtype=np.float32)
    mixed = np.zeros((max_len, 2), dtype=np.float32)
    for data in arrays:
        stereo = downmix_to_stereo(data)
        mixed[:len(stereo), :2] += stereo
    if prevent_clipping:
        peak = np.max(np.abs(mixed)) if mixed.size else 0.0
        if peak > 0.98:
            mixed /= peak / 0.98
    return mixed


def resample_audio(data: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """Resample 1D or 2D audio with polyphase/FFT anti-aliasing filtering."""
    if int(src_sr) == int(dst_sr) or len(data) == 0:
        return np.asarray(data, dtype=np.float32)
    src = int(src_sr)
    dst = int(dst_sr)
    if src <= 0 or dst <= 0:
        raise ValueError("sample rates must be positive")
    out_len = max(1, int(round(len(data) * (dst / src))))
    g = math.gcd(src, dst)
    up = dst // g
    down = src // g
    arr = np.asarray(data, dtype=np.float64)
    if max(up, down) <= 1000:
        padtype = "line" if len(arr) >= 2 else "constant"
        out = resample_poly(arr, up, down, axis=0, padtype=padtype)
    else:
        out = resample(arr, out_len, axis=0)
    if len(out) > out_len:
        out = out[:out_len]
    elif len(out) < out_len:
        pad = np.repeat(out[-1:], out_len - len(out), axis=0)
        out = np.concatenate([out, pad], axis=0)
    return np.asarray(out, dtype=np.float32)


def resample_linear(data: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """Backward-compatible alias delegating to anti-aliased polyphase resampling."""
    return resample_audio(data, src_sr, dst_sr)


def export_video_with_lyrics(audio_path: Path, lyrics_path: Path, output_path: Path, resolution: str = "1920x1080") -> None:
    """Render a simple compliant MP4 with dynamic timed lyric text using ffmpeg drawtext.

    This uses only ffmpeg/system fonts and contains no copyrighted assets.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    width, height = resolution.split("x")
    textfile = ffmpeg_filter_path(lyrics_path)
    filter_expr = (
        f"drawtext=textfile={textfile}:fontcolor=white:fontsize=48:"
        f"x=(w-text_w)/2:y=h*0.82:box=1:boxcolor=black@0.35:boxborderw=18"
    )
    cmd = [
        "ffmpeg", "-y", "-nostdin", "-f", "lavfi", "-i", f"color=c=0x111118:s={width}x{height}",
        "-protocol_whitelist", "file,pipe", "-i", str(audio_path), "-vf", filter_expr,
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(output_path),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=300, **subprocess_no_window_kwargs())
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        raise RuntimeError(f"ffmpeg MP4 export failed; {ffmpeg_install_hint('libx264')}") from exc
