"""Documented ACE Export Video implementation with explicit BDF Studio boundaries."""
from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from bdf_studio.core.models import Project
from bdf_studio.core.platform_utils import atomic_replace, subprocess_no_window_kwargs
from bdf_studio.core.video import validate_video_track
from bdf_studio.exporters.master import _resolve as _resolve_master_media_path
from bdf_studio.exporters.master import (
    export_master_wav,
)

VIDEO_EXPORT_CONTAINERS = {"mp4", "mov", "webm"}
VIDEO_EXPORT_VIDEO_CODECS = {"h264", "hevc", "vp8", "vp9"}
VIDEO_EXPORT_AUDIO_CODECS = {"aac", "mp3", "opus", "vorbis", "pcm_s16le"}
CONTAINER_VIDEO_CODECS = {
    "mp4": {"h264", "hevc"},
    "mov": {"h264", "hevc"},
    "webm": {"vp8", "vp9"},
}
CONTAINER_AUDIO_CODECS = {
    "mp4": {"aac", "mp3"},
    "mov": {"aac", "mp3", "pcm_s16le"},
    "webm": {"opus", "vorbis"},
}
SOURCE_COPY_COMPATIBILITY = {
    "mp4": {"h264": "h264", "hevc": "hevc"},
    "mov": {"h264": "h264", "hevc": "hevc"},
    "webm": {"vp8": "vp8", "vp9": "vp9"},
}


@dataclass(frozen=True)
class VideoExportSettings:
    file_type: str = "mp4"
    video_codec: str = "h264"
    audio_codec: str = "aac"
    width: int | None = None
    height: int | None = None
    frame_rate: float | None = None
    video_bitrate: str = "8M"
    audio_bitrate: str = "320k"
    use_source_codecs: bool = False


def _resolve(path_value: str, *, allowed_roots: Sequence[Path] | None = None) -> Path:
    return _resolve_master_media_path(path_value, allowed_roots=allowed_roots)


def probe_video_export_source(path: Path) -> dict:
    cmd = ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **subprocess_no_window_kwargs())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"ffprobe invocation failed for export video source: {exc}") from exc
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed for export video source: {(result.stderr or result.stdout)[-500:]}")
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("ffprobe returned invalid JSON for export video source") from exc
    streams = payload.get("streams") or []
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    if video is None:
        raise RuntimeError("export video source has no video stream")
    def fps(value: str | None) -> float:
        if not value or value == "0/0":
            return 0.0
        try:
            numerator, denominator = value.split("/", 1)
            rate = float(numerator) / float(denominator)
            return rate if math.isfinite(rate) and rate > 0 else 0.0
        except Exception:
            return 0.0
    def _parse_duration(*candidates: object) -> float:
        for raw in candidates:
            if raw is None or str(raw).strip().upper() in {"", "N/A"}:
                continue
            try:
                val = float(raw)
                if math.isfinite(val) and val >= 0.0:
                    return val
            except (TypeError, ValueError):
                continue
        return 0.0

    duration = _parse_duration(payload.get("format", {}).get("duration"), video.get("duration"))
    return {
        "format_name": str(payload.get("format", {}).get("format_name") or ""),
        "duration_seconds": duration,
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "codec": str(video.get("codec_name") or ""),
        "frame_rate": fps(video.get("avg_frame_rate")) or fps(video.get("r_frame_rate")) or 30.0,
    }


def validate_video_export_settings(settings: VideoExportSettings) -> VideoExportSettings:
    file_type = settings.file_type.lower().lstrip(".")
    video_codec = settings.video_codec.lower()
    audio_codec = settings.audio_codec.lower()
    if file_type not in VIDEO_EXPORT_CONTAINERS:
        raise ValueError(f"unsupported video export file type: {settings.file_type}")
    if video_codec not in VIDEO_EXPORT_VIDEO_CODECS or video_codec not in CONTAINER_VIDEO_CODECS[file_type]:
        raise ValueError(f"video codec {settings.video_codec} is not supported for {file_type}")
    if audio_codec not in VIDEO_EXPORT_AUDIO_CODECS or audio_codec not in CONTAINER_AUDIO_CODECS[file_type]:
        raise ValueError(f"audio codec {settings.audio_codec} is not supported for {file_type}")
    width = settings.width
    height = settings.height
    if (width is None) != (height is None):
        raise ValueError("video export resolution requires both width and height")
    if width is not None and (width < 16 or width > 7680 or height is None or height < 16 or height > 4320):
        raise ValueError("video export resolution must be within 16x16 and 7680x4320")
    frame_rate = settings.frame_rate
    if frame_rate is not None and not 1.0 <= float(frame_rate) <= 120.0:
        raise ValueError("video export frame rate must be within 1..120 fps")
    bitrate_pattern = re.compile(r"^[0-9]+(?:\.[0-9]+)?[kKmM]?$")
    if not bitrate_pattern.fullmatch(settings.video_bitrate) or not bitrate_pattern.fullmatch(settings.audio_bitrate):
        raise ValueError("video/audio bitrates must be numeric ffmpeg bitrates such as 8M or 320k")
    return VideoExportSettings(
        file_type=file_type,
        video_codec=video_codec,
        audio_codec=audio_codec,
        width=width,
        height=height,
        frame_rate=float(frame_rate) if frame_rate is not None else None,
        video_bitrate=settings.video_bitrate,
        audio_bitrate=settings.audio_bitrate,
        use_source_codecs=bool(settings.use_source_codecs),
    )


def video_export_range_ticks(project: Project, range_mode: str = "video", start_ticks: int | None = None, end_ticks: int | None = None) -> tuple[int, int]:
    """Resolve documented export ranges, with explicit BDF Studio interpretations where undocumented."""
    clip = project.video_track.clip
    if clip is None:
        raise ValueError("Export Video is available only when the project contains a video")
    if start_ticks is not None or end_ticks is not None:
        if start_ticks is None or end_ticks is None:
            raise ValueError("video export range requires both start_ticks and end_ticks")
        start, end = int(start_ticks), int(end_ticks)
    elif range_mode == "video":
        # ACE does not define whether a nonzero-start clip keeps leading blank time.
        # BDF Studio interprets Video Range as starting at the clip's first timeline frame.
        start, end = clip.start_ticks, clip.start_ticks + clip.duration_ticks
    elif range_mode == "loop":
        raw = (project.metadata or {}).get("playback_loop") or {}
        if not isinstance(raw, dict) or raw.get("start") is None or raw.get("end") is None:
            raise ValueError("video export loop range requires a saved playback loop brace")
        try:
            raw_start = float(raw["start"])
            raw_end = float(raw["end"])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid playback_loop range") from exc
        if not math.isfinite(raw_start) or not math.isfinite(raw_end):
            raise ValueError("invalid playback_loop range")
        start, end = int(round(raw_start)), int(round(raw_end))
    elif range_mode == "whole":
        # BDF Studio uses the same beginning-through-last-clip project span as audio export.
        start, end = 0, max(int(project.duration_ticks()), clip.start_ticks + clip.duration_ticks)
    else:
        raise ValueError(f"unsupported video export range mode: {range_mode}")
    if start < 0 or end <= start:
        raise ValueError("video export range must satisfy 0 <= start < end")
    return start, end


def video_picture_transform_active(clip) -> bool:
    """Whether non-destructive picture controls require a real video re-encode."""
    return bool(
        abs(float(clip.scale) - 1.0) > 1e-9
        or abs(float(clip.offset_x)) > 1e-9
        or abs(float(clip.offset_y)) > 1e-9
        or int(clip.fade_in_ms) > 0
        or int(clip.fade_out_ms) > 0
    )


def _fit_dimensions(source_width: int, source_height: int, canvas_width: int, canvas_height: int) -> tuple[int, int]:
    if source_width <= 0 or source_height <= 0:
        return canvas_width, canvas_height
    ratio = min(canvas_width / source_width, canvas_height / source_height)
    return max(2, int(round(source_width * ratio))), max(2, int(round(source_height * ratio)))


def _transformed_picture_filter(
    clip,
    source_width: int,
    source_height: int,
    canvas_width: int,
    canvas_height: int,
    frame_rate: float,
    source_start: float,
    source_end: float,
    source_offset_seconds: float,
    clip_duration_seconds: float,
    pre_seconds: float,
    post_seconds: float,
    total_seconds: float,
) -> str:
    """Build the exact non-destructive picture transform/fade graph.

    BDF Studio semantics are shared with the browser monitor: fit the source in the
    canvas, scale around frame center, translate by normalized canvas fractions,
    then composite over black. Alpha fades are applied before trimming so their
    phase remains anchored to the source clip start even for mid-clip exports.
    """
    fit_width, fit_height = _fit_dimensions(source_width, source_height, canvas_width, canvas_height)
    scale = max(0.25, min(4.0, float(clip.scale)))
    scaled_width = max(2, int(round(fit_width * scale)))
    scaled_height = max(2, int(round(fit_height * scale)))
    parts = [
        "setpts=PTS-STARTPTS",
        f"scale={fit_width}:{fit_height}:flags=bilinear",
        f"scale={scaled_width}:{scaled_height}:flags=bilinear",
        "format=rgba",
    ]
    fade_in_seconds = max(0.0, int(clip.fade_in_ms) / 1000.0)
    fade_out_seconds = max(0.0, int(clip.fade_out_ms) / 1000.0)
    if fade_in_seconds > 0:
        parts.append(f"fade=t=in:st={source_offset_seconds:.6f}:d={fade_in_seconds:.6f}:alpha=1")
    if fade_out_seconds > 0:
        fade_out_start = source_offset_seconds + max(0.0, clip_duration_seconds - fade_out_seconds)
        parts.append(f"fade=t=out:st={fade_out_start:.6f}:d={fade_out_seconds:.6f}:alpha=1")
    parts.extend([
        f"trim=start={source_start:.6f}:end={source_end:.6f}",
        "setpts=PTS-STARTPTS",
        f"tpad=start_duration={pre_seconds:.6f}:stop_duration={post_seconds:.6f}:start_mode=add:stop_mode=add:color=black",
        f"trim=duration={total_seconds:.6f}",
        "setpts=PTS-STARTPTS",
    ])
    offset_x = max(-1.0, min(1.0, float(clip.offset_x)))
    offset_y = max(-1.0, min(1.0, float(clip.offset_y)))
    return ";".join([
        f"[0:v]{','.join(parts)}[vid]",
        f"color=c=black:s={canvas_width}x{canvas_height}:r={frame_rate:.6f}:d={total_seconds:.6f}[base]",
        f"[base][vid]overlay=x=(W-w)/2+({offset_x:.9f})*W:y=(H-h)/2+({offset_y:.9f})*H:eof_action=pass,format=yuv420p[vout]",
    ])


def _encoder_arguments(settings: VideoExportSettings, copy_video: bool) -> list[str]:
    if copy_video:
        video_args = ["-c:v", "copy"]
    elif settings.video_codec == "h264":
        video_args = ["-c:v", "libx264", "-preset", "medium", "-b:v", settings.video_bitrate, "-pix_fmt", "yuv420p"]
    elif settings.video_codec == "hevc":
        video_args = ["-c:v", "libx265", "-preset", "medium", "-b:v", settings.video_bitrate, "-pix_fmt", "yuv420p", "-tag:v", "hvc1"]
    elif settings.video_codec == "vp9":
        video_args = ["-c:v", "libvpx-vp9", "-b:v", settings.video_bitrate, "-pix_fmt", "yuv420p"]
    else:
        video_args = ["-c:v", "libvpx", "-b:v", settings.video_bitrate, "-pix_fmt", "yuv420p"]
    if settings.audio_codec == "aac":
        audio_args = ["-c:a", "aac", "-b:a", settings.audio_bitrate]
    elif settings.audio_codec == "mp3":
        audio_args = ["-c:a", "libmp3lame", "-b:a", settings.audio_bitrate]
    elif settings.audio_codec == "opus":
        audio_args = ["-c:a", "libopus", "-b:a", settings.audio_bitrate]
    elif settings.audio_codec == "vorbis":
        audio_args = ["-c:a", "libvorbis", "-b:a", settings.audio_bitrate]
    else:
        audio_args = ["-c:a", "pcm_s16le"]
    return video_args + audio_args


def export_project_video(
    project: Project,
    output_path: Path,
    range_mode: str = "video",
    settings: VideoExportSettings | None = None,
    start_ticks: int | None = None,
    end_ticks: int | None = None,
    sample_rate: int = 48000,
) -> Path:
    """Mux the project master mix with the imported video for a documented ACE Export Video slice.

    The public documentation does not define exact audio-source inclusion or boundary edge cases.
    BDF Studio explicitly exports the same transport/master mix state (including embedded video audio
    when not detached/muted/soloed out), starts Video Range at the clip boundary, and uses black
    frames where a larger export range extends beyond the single video segment.
    """
    settings = validate_video_export_settings(settings or VideoExportSettings())
    validate_video_track(project)
    clip = project.video_track.clip
    if clip is None:
        raise ValueError("Export Video is available only when the project contains a video")
    source = _resolve(clip.path)
    if not source.exists():
        raise ValueError("video clip source file does not exist")
    source_info = probe_video_export_source(source)
    start, end = video_export_range_ticks(project, range_mode, start_ticks=start_ticks, end_ticks=end_ticks)
    range_start_seconds = project.ticks_to_seconds(start)
    range_end_seconds = project.ticks_to_seconds(end)
    total_seconds = range_end_seconds - range_start_seconds
    if total_seconds <= 0:
        raise ValueError("video export range resolves to an empty segment")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    width = settings.width or source_info["width"] or 1280
    height = settings.height or source_info["height"] or 720
    # YUV420 hardware-compatible exports require even dimensions.
    width -= width % 2
    height -= height % 2
    frame_rate = settings.frame_rate or source_info["frame_rate"] or 30.0
    clip_start_seconds = project.ticks_to_seconds(clip.start_ticks)
    clip_end_seconds = clip_start_seconds + project.tick_duration_seconds(clip.start_ticks, clip.duration_ticks)
    source_offset_seconds = (
        project.seconds_between_ticks(clip.start_ticks - int(clip.offset_ticks), clip.start_ticks)
        if clip.offset_ticks
        else 0.0
    )
    source_remaining_seconds = max(0.0, float(source_info["duration_seconds"]) - source_offset_seconds)
    intersection_start = max(range_start_seconds, clip_start_seconds)
    intersection_end = min(range_end_seconds, clip_end_seconds, clip_start_seconds + source_remaining_seconds)
    has_intersection = intersection_end > intersection_start + 1e-6

    exact_source_span = (
        has_intersection
        and abs(intersection_start - clip_start_seconds) <= 0.001
        and not clip.offset_ticks
        and abs((intersection_end - intersection_start) - total_seconds) <= 0.001
        and abs(total_seconds - float(source_info["duration_seconds"])) <= 0.08
        and not settings.width and not settings.height and settings.frame_rate is None
        and not video_picture_transform_active(clip)
    )
    compatible_copy = SOURCE_COPY_COMPATIBILITY[settings.file_type].get(source_info["codec"]) == settings.video_codec
    copy_video = bool(settings.use_source_codecs and exact_source_span and compatible_copy)

    with tempfile.TemporaryDirectory(prefix="bdf-studio-video-export-", dir=output_path.parent) as temporary:
        tempdir = Path(temporary)
        master = tempdir / "master.wav"
        export_master_wav(project, master, sample_rate=sample_rate, start_ticks=start, end_ticks=end)
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file,pipe", "-i", str(source),
            "-protocol_whitelist", "file,pipe", "-i", str(master),
        ]
        filter_parts: list[str] = []
        if copy_video:
            map_video = "0:v:0"
        elif has_intersection:
            source_start = source_offset_seconds + max(0.0, intersection_start - clip_start_seconds)
            source_end = source_offset_seconds + max(source_start - source_offset_seconds, intersection_end - clip_start_seconds)
            pre = max(0.0, intersection_start - range_start_seconds)
            post = max(0.0, range_end_seconds - intersection_end)
            if video_picture_transform_active(clip):
                clip_duration_seconds = min(project.tick_duration_seconds(clip.start_ticks, clip.duration_ticks), source_remaining_seconds)
                filter_parts.append(_transformed_picture_filter(
                    clip,
                    int(source_info["width"]),
                    int(source_info["height"]),
                    width,
                    height,
                    frame_rate,
                    source_start,
                    source_end,
                    source_offset_seconds,
                    clip_duration_seconds,
                    pre,
                    post,
                    total_seconds,
                ))
            else:
                scale_pad = (
                    f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,fps={frame_rate:.6f}"
                )
                filter_parts.append(
                    f"[0:v]trim=start={source_start:.6f}:end={source_end:.6f},setpts=PTS-STARTPTS,"
                    f"{scale_pad},tpad=start_duration={pre:.6f}:stop_duration={post:.6f}:start_mode=add:stop_mode=add:color=black,"
                    f"trim=duration={total_seconds:.6f},setpts=PTS-STARTPTS,format=yuv420p[vout]"
                )
            map_video = "[vout]"
        else:
            cmd.extend(["-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r={frame_rate:.6f}:d={total_seconds:.6f}"])
            map_video = "2:v:0"
        cmd.extend(["-map", map_video, "-map", "1:a:0"])
        if filter_parts:
            cmd.extend(["-filter_complex", ";".join(filter_parts)])
        muxer = {"mp4": "mp4", "mov": "mov", "webm": "webm"}[settings.file_type]
        cmd.extend([
            *_encoder_arguments(settings, copy_video),
            "-t", f"{total_seconds:.6f}",
            "-f", muxer,
            "-metadata", f"title={project.title}",
        ])
        if settings.file_type in {"mp4", "mov"}:
            cmd.extend(["-movflags", "+faststart"])
        staged = tempdir / output_path.name
        cmd.append(str(staged))
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, **subprocess_no_window_kwargs())
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"ffmpeg Export Video invocation failed: {exc}") from exc
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg Export Video failed:\n{(result.stderr or result.stdout)[-1600:]}")
        if not staged.exists() or staged.stat().st_size < 100:
            raise RuntimeError("ffmpeg produced no valid Export Video output")
        atomic_replace(staged, output_path)
    return output_path
