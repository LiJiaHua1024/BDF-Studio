"""Measured arrangement placement for externally imported audio files."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import soundfile as sf

from bdf_studio.core.audio_editing import auto_analyze_long_clip_tempo
from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import AudioClip, Project, Track, TrackType, new_id
from bdf_studio.core.platform_utils import (
    atomic_replace,
    exclusive_file_lock,
    sanitize_filename_component,
    subprocess_no_window_kwargs,
)

AUDIO_DRAG_EXTENSIONS = {".wav", ".flac", ".ogg", ".mp3", ".m4a", ".aac", ".aiff", ".aif", ".ape"}
FFMPEG_DECODE_PROBE_TIMEOUT_SECONDS = 120.0
MAX_FFMPEG_PROBE_STDERR_BYTES = 64 * 1024


def validate_audio_import_filename(filename: str) -> str:
    """Return a safe display filename after checking the bounded drag-import format set."""
    safe = sanitize_filename_component(filename or "audio.wav", fallback="audio.wav", preserve_spaces=True)
    suffix = Path(safe).suffix.lower()
    if suffix not in AUDIO_DRAG_EXTENSIONS:
        raise ValueError("audio file drag import supports .wav/.flac/.ogg/.mp3/.m4a/.aac/.aiff/.aif/.ape files")
    return safe


def probe_audio_file(path: Path, decode_exact: bool = True) -> dict[str, Any]:
    """Probe duration/sample rate with SoundFile, falling back to ffmpeg for compressed containers.

    Import placement uses ``decode_exact=True`` so duration is measured from decoded PCM
    frames and mid-stream corruption fails loudly. Media listings may use the cheaper
    ffprobe estimate because they run repeatedly and must not decode every large file.
    """
    try:
        info = sf.info(path)
        if info.frames and info.samplerate > 0:
            return {
                "frames": int(info.frames),
                "sample_rate": int(info.samplerate),
                "channels": int(info.channels),
                "duration_seconds": float(info.frames) / float(info.samplerate),
                "probe": "soundfile",
            }
    except Exception:
        pass
    try:
        completed = subprocess.run(
            [
                "ffprobe", "-v", "error", "-print_format", "json",
                "-show_entries", "format=duration:stream=codec_type,sample_rate,channels",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        if completed.returncode != 0:
            raise ValueError((completed.stderr or "ffprobe failed").strip())
        payload = json.loads(completed.stdout or "{}")
        stream = next((item for item in payload.get("streams") or [] if item.get("codec_type") == "audio"), None)
        duration = float((payload.get("format") or {}).get("duration") or 0.0)
        sample_rate = int(stream.get("sample_rate") or 0) if stream else 0
        if not stream or sample_rate <= 0 or duration <= 0:
            raise ValueError("audio file has no measurable audio stream")
        channels = int(stream.get("channels") or 0)
        if channels <= 0:
            raise ValueError("audio stream has no channel count")
        if not decode_exact:
            return {
                "frames": int(round(duration * sample_rate)),
                "sample_rate": sample_rate,
                "channels": channels,
                "duration_seconds": duration,
                "probe": "ffprobe",
            }
        # Container metadata for AAC/M4A-like inputs can be estimated or missing exact
        # sample counts. Decode once in streaming PCM chunks so duration is measured
        # from the real audio stream and mid-file decode corruption fails loudly.
        process = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-map", "0:a:0", "-f", "s16le", "-acodec", "pcm_s16le", "-ac", str(channels), "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **subprocess_no_window_kwargs(),
        )
        pcm_bytes = 0
        stderr_chunks: list[bytes] = []
        stderr_bytes = 0
        timed_out = threading.Event()

        def _drain_stderr() -> None:
            nonlocal stderr_bytes
            if process.stderr is None:
                return
            while True:
                chunk = process.stderr.read(4096)
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8", errors="replace")
                if stderr_bytes < MAX_FFMPEG_PROBE_STDERR_BYTES:
                    take = chunk[: MAX_FFMPEG_PROBE_STDERR_BYTES - stderr_bytes]
                    stderr_chunks.append(take)
                    stderr_bytes += len(take)

        def _on_timeout() -> None:
            timed_out.set()
            try:
                process.kill()
            except OSError:
                pass

        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stderr_thread.start()
        timer = threading.Timer(FFMPEG_DECODE_PROBE_TIMEOUT_SECONDS, _on_timeout)
        timer.start()
        try:
            assert process.stdout is not None
            while True:
                chunk = process.stdout.read(1024 * 1024)
                if not chunk:
                    break
                pcm_bytes += len(chunk)
            decode_rc = process.wait(timeout=5)
        except subprocess.TimeoutExpired as exc:
            timed_out.set()
            try:
                process.kill()
                process.wait(timeout=2)
            except OSError:
                pass
            raise ValueError("ffmpeg decode timed out while probing the audio stream") from exc
        finally:
            timer.cancel()
            stderr_thread.join(timeout=5)
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
        decode_error = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
        if timed_out.is_set():
            raise ValueError("ffmpeg decode timed out while probing the audio stream")
        if decode_rc != 0 or pcm_bytes <= 0:
            raise ValueError(decode_error or "ffmpeg could not decode the audio stream")
        frames = pcm_bytes // max(1, channels * 2)
        if frames <= 0:
            raise ValueError("audio file has no decoded samples")
        return {
            "frames": frames,
            "sample_rate": sample_rate,
            "channels": channels,
            "duration_seconds": frames / float(sample_rate),
            "probe": "ffmpeg-decode",
        }
    except Exception as exc:
        raise ValueError(f"invalid audio clip: {exc}") from exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decoded_audio_cache(path: Path, cache_root: Path) -> Path:
    """Return an atomic PCM WAV cache for browser playback of ffmpeg-only audio files."""
    if path.suffix.lower() != ".ape":
        raise ValueError("decoded audio cache is currently bounded to Monkey's Audio .ape files")
    digest_hex = _sha256_file(path)
    cache_root.mkdir(parents=True, exist_ok=True)
    output = cache_root / f"{digest_hex}.wav"
    lock_path = cache_root / "lifecycle.lock"
    with exclusive_file_lock(lock_path):
        if output.exists() and output.stat().st_size > 44:
            return output
        fd, temporary_name = tempfile.mkstemp(prefix="decode-", suffix=".wav", dir=cache_root)
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            completed = subprocess.run(
                [
                    "ffmpeg", "-y", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-map", "0:a:0",
                    "-acodec", "pcm_s24le", str(temporary),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
                **subprocess_no_window_kwargs(),
            )
            if completed.returncode != 0 or not temporary.exists() or temporary.stat().st_size <= 44:
                raise ValueError((completed.stderr or "ffmpeg could not decode audio").strip())
            atomic_replace(temporary, output)
            return output
        except Exception:
            temporary.unlink(missing_ok=True)
            raise


def delete_audio_source_and_orphaned_decode_cache(path: Path, media_root: Path, cache_root: Path) -> None:
    """Delete source media and cache under the same lifecycle lock used by decoding."""
    if path.suffix.lower() != ".ape":
        path.unlink()
        return
    digest = _sha256_file(path)
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / "lifecycle.lock"
    with exclusive_file_lock(lock_path):
        duplicate_remains = False
        for candidate in media_root.iterdir() if media_root.exists() else []:
            if candidate == path or not candidate.is_file() or candidate.suffix.lower() != ".ape":
                continue
            if _sha256_file(candidate) == digest:
                duplicate_remains = True
                break
        path.unlink()
        if not duplicate_remains:
            (cache_root / f"{digest}.wav").unlink(missing_ok=True)


def copy_audio_imports_to_uploads(items: Iterable[tuple[Path, str]], uploads: Path) -> list[tuple[Path, str]]:
    """Copy validated local/temporary imports into the durable media library directory."""
    uploads.mkdir(parents=True, exist_ok=True)
    copied: list[tuple[Path, str]] = []
    try:
        for source, original_name in items:
            safe = validate_audio_import_filename(original_name or source.name)
            destination = uploads / f"{new_id('clip')}_{safe}"
            shutil.copyfile(source, destination)
            copied.append((destination, safe))
        return copied
    except Exception:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise


def place_imported_audio_file_batch(
    project: Project,
    items: Iterable[tuple[Path, str]],
    target_track_id: str | None = None,
    start_ticks: int = 0,
) -> dict[str, Any]:
    """Atomically place measured external audio files in arrangement order.

    A single file may target an audio/accompaniment lane. Multi-file drops are a bounded
    empty-canvas slice: every file creates one new audio track in drop order at the same
    file-zero tick. ACE documents multi-file import but not exact occupied-lane reuse or
    insertion internals, so those drops fail loudly rather than guessing. Duration ticks
    are measured from the actual arrangement start through the destination tempo map.
    """
    parsed = list(items)
    if not parsed:
        raise ValueError("audio file import requires at least one audio file")
    if len(parsed) > 1 and target_track_id:
        raise ValueError("multi-file audio drag import currently requires an empty arrangement canvas; drop files individually onto an existing audio track")
    start_ticks = int(start_ticks)
    if start_ticks < 0:
        raise ValueError("audio file import start must be non-negative")

    probed: list[tuple[Path, str, dict[str, Any]]] = []
    for path, original_name in parsed:
        safe = validate_audio_import_filename(original_name or path.name)
        probed.append((Path(path), safe, probe_audio_file(Path(path))))

    working = project.model_copy(deep=True)
    target: Track | None = None
    if target_track_id:
        target = working.track(target_track_id)
        if target.type not in {TrackType.AUDIO, TrackType.ACCOMPANIMENT}:
            raise ValueError("imported audio clips can only be dropped onto audio/accompaniment tracks or empty arrangement canvas")

    file_results: list[dict[str, Any]] = []
    touched: list[Track] = []
    clips: list[AudioClip] = []
    for index, (path, safe, info) in enumerate(probed):
        if index == 0 and target is not None:
            track = target
        else:
            track = working.add_track(Track(name=f"Audio — {Path(safe).stem}", type=TrackType.AUDIO, color="#ff8f5a"))
        duration_ticks = working.seconds_to_ticks_from(start_ticks, float(info["duration_seconds"]))
        if duration_ticks <= 0:
            raise ValueError(f"audio file has no positive musical duration: {safe}")
        clip = AudioClip(
            path=str(path),
            start_ticks=start_ticks,
            duration_ticks=duration_ticks,
            label=Path(safe).stem,
        )
        auto_analyze_long_clip_tempo(working, clip)
        track.clips.append(clip)
        track.clips.sort(key=lambda item: item.start_ticks)
        if all(existing.id != track.id for existing in touched):
            touched.append(track)
        clips.append(clip)
        file_results.append({
            "index": index,
            "name": safe,
            "track_id": track.id,
            "track_name": track.name,
            "clip_id": clip.id,
            "duration_seconds": float(info["duration_seconds"]),
            "sample_rate": int(info["sample_rate"]),
            "channels": int(info["channels"]),
            "duration_ticks": duration_ticks,
            "probe": str(info["probe"]),
        })

    validate_project(working)
    project.tracks = working.tracks
    project.updated_at = working.updated_at
    validate_project(project)
    return {
        "tracks": touched,
        "clips": clips,
        "file_results": file_results,
        "files_imported": len(parsed),
    }
