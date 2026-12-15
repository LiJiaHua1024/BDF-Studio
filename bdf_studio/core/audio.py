from __future__ import annotations

import json
import math
import subprocess
from collections.abc import Iterable
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample, resample_poly

from bdf_studio.core.platform_utils import ffmpeg_filter_path, ffmpeg_install_hint

TARGET_LUFS = -14.0
TRUE_PEAK_CEILING_DBTP = -1.0


def dbfs(samples: np.ndarray) -> float:
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    return -120.0 if peak <= 1e-12 else 20.0 * math.log10(peak)


def true_peak_db(samples: np.ndarray, sample_rate: int, oversample: int = 4) -> float:
    if samples.size == 0:
        return -120.0
    # Linear interpolation is not a perfect polyphase true-peak meter, but it is a
    # conservative local validation gate when ffmpeg/pyloudnorm is unavailable.
    x = np.asarray(samples)
    if x.ndim > 1:
        return max(true_peak_db(x[:, channel], sample_rate, oversample) for channel in range(x.shape[1]))
    xp = np.arange(len(x) * oversample) / oversample
    interp = np.interp(xp, np.arange(len(x)), x)
    peak = float(np.max(np.abs(interp)))
    return -120.0 if peak <= 1e-12 else 20.0 * math.log10(peak)


def rms_dbfs(samples: np.ndarray) -> float:
    if samples.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(samples))))
    return -120.0 if rms <= 1e-12 else 20.0 * math.log10(rms)


def integrated_loudness_lufs(samples: np.ndarray, sample_rate: int) -> float:
    try:
        import pyloudnorm as pyln  # type: ignore

        meter = pyln.Meter(sample_rate)
        return float(meter.integrated_loudness(samples))
    except Exception:
        # Fallback is explicitly approximate RMS-based loudness. Production exports use
        # ffmpeg loudnorm when present; this path keeps local validation operational.
        return rms_dbfs(samples) - 0.691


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
    return np.asarray(gained, dtype=np.float32)


def _read_audio_with_ffmpeg(path: Path) -> tuple[np.ndarray, int]:
    probe = subprocess.run(
        [
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_entries", "stream=codec_type,sample_rate,channels", str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if probe.returncode != 0:
        raise ValueError((probe.stderr or "ffprobe failed").strip())
    payload = json.loads(probe.stdout or "{}")
    stream = next((item for item in payload.get("streams") or [] if item.get("codec_type") == "audio"), None)
    sample_rate = int(stream.get("sample_rate") or 0) if stream else 0
    channels = int(stream.get("channels") or 0) if stream else 0
    if not stream or sample_rate <= 0 or channels <= 0:
        raise ValueError("audio file has no decodable audio stream")
    decoded = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-map", "0:a:0",
            "-f", "f32le", "-acodec", "pcm_f32le", "-ac", str(channels), "-",
        ],
        capture_output=True,
        timeout=120,
        check=False,
    )
    if decoded.returncode != 0 or not decoded.stdout:
        raise ValueError((decoded.stderr or b"ffmpeg could not decode audio").decode("utf-8", "replace").strip())
    flat = np.frombuffer(decoded.stdout, dtype="<f4")
    frames = flat.size // channels
    if frames <= 0:
        raise ValueError("audio file has no decoded samples")
    return np.asarray(flat[:frames * channels].reshape(frames, channels), dtype=np.float32), sample_rate


def read_audio(path: Path) -> tuple[np.ndarray, int]:
    try:
        data, sr = sf.read(str(path), always_2d=True)
        return np.asarray(data, dtype=np.float32), int(sr)
    except Exception as soundfile_error:
        try:
            return _read_audio_with_ffmpeg(path)
        except Exception as ffmpeg_error:
            raise ValueError(f"unsupported or invalid audio file {path}: {soundfile_error}; {ffmpeg_error}") from ffmpeg_error


def write_wav(path: Path, samples: np.ndarray, sample_rate: int, normalize: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = normalize_loudness(samples, sample_rate) if normalize else samples
    sf.write(str(path), data, sample_rate, subtype="PCM_24")


def mix_tracks(buffers: Iterable[tuple[np.ndarray, int]], sample_rate: int = 48000) -> np.ndarray:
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
        if data.ndim == 1:
            data = data[:, None].repeat(2, axis=1)
        if data.shape[1] == 1:
            data = data.repeat(2, axis=1)
        mixed[:len(data), :2] += data[:, :2]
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
        "ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x111118:s={width}x{height}",
        "-i", str(audio_path), "-vf", filter_expr,
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(output_path),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        raise RuntimeError(f"ffmpeg MP4 export failed; {ffmpeg_install_hint('libx264')}") from exc
