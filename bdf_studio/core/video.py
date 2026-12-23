"""Documented ACE Video Track operations with explicit boundary validation."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

from bdf_studio.core.models import AudioClip, Project, Track, TrackType, VideoClip, new_id
from bdf_studio.core.platform_utils import sanitize_filename_component, subprocess_no_window_kwargs

VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".m4v"}
MAX_VIDEO_SECONDS = 45 * 60
MAX_VIDEO_BYTES = 2 * 1024 * 1024 * 1024


def probe_video(path: Path) -> dict:
    if not path.exists() or not path.is_file():
        raise ValueError("video file does not exist")
    if path.stat().st_size > MAX_VIDEO_BYTES:
        raise ValueError("video exceeds the documented 2GB limit")
    command = [
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **subprocess_no_window_kwargs())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("video metadata probe failed") from exc
    if result.returncode != 0:
        raise ValueError("video file is not readable by ffprobe")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("video metadata probe returned invalid data") from exc
    streams = payload.get("streams") or []
    video_stream = next((item for item in streams if item.get("codec_type") == "video"), None)
    if video_stream is None:
        raise ValueError("file contains no video stream")
    duration = 0.0
    for candidate in (payload.get("format", {}).get("duration"), video_stream.get("duration")):
        if candidate is None or str(candidate).strip().upper() == "N/A":
            continue
        try:
            parsed = float(candidate)
        except (TypeError, ValueError):
            continue
        if math.isfinite(parsed) and parsed > 0:
            duration = parsed
            break
    if not duration > 0:
        raise ValueError("video duration is empty or unavailable")
    if duration > MAX_VIDEO_SECONDS + 0.5:
        raise ValueError("video exceeds the documented 45 minute limit")
    return {
        "duration_seconds": duration,
        "width": int(video_stream.get("width") or 0),
        "height": int(video_stream.get("height") or 0),
        "has_audio": any(item.get("codec_type") == "audio" for item in streams),
    }


def validate_video_track(project: Project) -> None:
    state = project.video_track
    clip = state.clip
    if clip is None:
        return
    if not clip.path:
        raise ValueError("video clip path must not be empty")
    if clip.offset_ticks < 0:
        raise ValueError("video offset_ticks must be non-negative")
    if clip.fade_in_ticks < 0 or clip.fade_out_ticks < 0 or clip.fade_in_ticks + clip.fade_out_ticks > clip.duration_ticks:
        raise ValueError("video fades must fit inside the clip duration")
    if not 0.25 <= float(clip.scale) <= 4.0:
        raise ValueError("video picture scale must be within 0.25–4.0")
    if not -1.0 <= float(clip.offset_x) <= 1.0 or not -1.0 <= float(clip.offset_y) <= 1.0:
        raise ValueError("video picture offsets must be normalized within [-1, 1]")
    duration_ms = project.tick_duration_seconds(clip.start_ticks, clip.duration_ticks) * 1000.0
    if clip.fade_in_ms < 0 or clip.fade_out_ms < 0 or clip.fade_in_ms + clip.fade_out_ms > duration_ms + 0.5:
        raise ValueError("video visual fades must fit inside the clip duration")
    if not 0.0 <= state.volume <= 2.0:
        raise ValueError("video track volume must be normalized in [0, 2]")


def configure_video_track(project: Project, visible=None, mute=None, solo=None, volume=None) -> object:
    state = project.video_track
    original = state.model_copy(deep=True)
    try:
        if visible is not None:
            state.visible = bool(visible)
        if mute is not None:
            state.mute = bool(mute)
        if solo is not None:
            state.solo = bool(solo)
        if volume is not None:
            try:
                value = float(volume)
            except (TypeError, ValueError) as exc:
                raise ValueError("video track volume must be normalized in [0, 2]") from exc
            if not math.isfinite(value) or not 0.0 <= value <= 2.0:
                raise ValueError("video track volume must be normalized in [0, 2]")
            state.volume = value
        validate_video_track(project)
    except Exception:
        state.visible = original.visible
        state.mute = original.mute
        state.solo = original.solo
        state.volume = original.volume
        raise
    project.touch()
    return state


def copy_video_into_media(source: Path, media_root: Path, move: bool = False) -> Path:
    suffix = source.suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        raise ValueError(f"unsupported video format: {suffix or '<none>'}")
    media_root.mkdir(parents=True, exist_ok=True)
    safe = sanitize_filename_component(source.name, fallback=f"video{suffix}")
    destination = media_root / f"{new_id('video')}_{safe}"
    if move:
        shutil.move(str(source), str(destination))
    else:
        shutil.copyfile(source, destination)
    return destination


def clip_for_video(project: Project, path: Path, start_ticks: int, label: str = "") -> VideoClip:
    metadata = probe_video(path)
    start = max(0, int(round(start_ticks)))
    duration_ticks = project.seconds_to_ticks_from(start, metadata["duration_seconds"])
    if duration_ticks <= 0:
        raise ValueError("video duration resolves to zero musical ticks")
    return VideoClip(
        path=str(path),
        start_ticks=start,
        duration_ticks=duration_ticks,
        label=label or path.stem,
        **metadata,
    )


def import_video_clip(project: Project, source: Path, media_root: Path, start_ticks: int = 0, label: str = "", move_source: bool = False) -> VideoClip:
    if project.video_track.clip is not None:
        raise ValueError("only one video segment is supported; replace the existing video explicitly")
    suffix = source.suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        raise ValueError(f"unsupported video format: {suffix or '<none>'}")
    clip = clip_for_video(project, source, start_ticks, label or source.stem)
    original_clip = project.video_track.clip
    original_visible = project.video_track.visible
    try:
        project.video_track.clip = clip
        project.video_track.visible = True
        validate_video_track(project)
    except Exception:
        project.video_track.clip = original_clip
        project.video_track.visible = original_visible
        raise
    try:
        copied = copy_video_into_media(source, media_root, move=move_source)
    except Exception:
        project.video_track.clip = original_clip
        project.video_track.visible = original_visible
        raise
    clip.path = str(copied)
    project.touch()
    return clip


def replace_video_clip(project: Project, source: Path, media_root: Path, label: str = "", move_source: bool = False) -> VideoClip:
    existing = project.video_track.clip
    if existing is None:
        raise ValueError("no video clip exists to replace")
    suffix = source.suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        raise ValueError(f"unsupported video format: {suffix or '<none>'}")
    replacement = clip_for_video(project, source, existing.start_ticks, label or source.stem)
    # ACE documents replacement but not whether timing or audio edits are preserved.
    # BDF Studio explicitly preserves timeline geometry/gain/fades and clears detached-audio linkage.
    replacement.duration_ticks = existing.duration_ticks
    replacement.fade_in_ticks = existing.fade_in_ticks
    replacement.fade_out_ticks = existing.fade_out_ticks
    replacement.gain_db = existing.gain_db
    replacement.scale = existing.scale
    replacement.offset_x = existing.offset_x
    replacement.offset_y = existing.offset_y
    replacement.fade_in_ms = existing.fade_in_ms
    replacement.fade_out_ms = existing.fade_out_ms
    original_clip = project.video_track.clip
    try:
        project.video_track.clip = replacement
        validate_video_track(project)
    except Exception:
        project.video_track.clip = original_clip
        raise
    try:
        copied = copy_video_into_media(source, media_root, move=move_source)
    except Exception:
        project.video_track.clip = original_clip
        raise
    replacement.path = str(copied)
    if existing.audio_detached and existing.detached_clip_id:
        detached_id = existing.detached_clip_id
        detached_path: str | None = None
        for track in list(project.tracks):
            for idx, audio_clip in enumerate(track.clips):
                if audio_clip.id == detached_id:
                    detached_path = audio_clip.path
                    track.clips.pop(idx)
                    if (
                        not track.clips
                        and not track.notes
                        and not track.midi_clips
                        and not track.vocal_clips
                        and not track.breaths
                    ):
                        project.tracks = [item for item in project.tracks if item.id != track.id]
                    break
        if detached_path:
            try:
                p = Path(detached_path).resolve()
                if p.is_relative_to(media_root.resolve()) and p.exists():
                    still_used = any(
                        Path(c.path).resolve() == p
                        for t in project.tracks
                        for c in t.clips
                        if c.path
                    )
                    if not still_used:
                        p.unlink(missing_ok=True)
            except OSError:
                pass
    project.touch()
    return replacement


def update_video_clip(project: Project, patch: dict) -> VideoClip:
    clip = project.video_track.clip
    if clip is None:
        raise KeyError("video clip not found")
    allowed = {"start_ticks", "fade_in_ticks", "fade_out_ticks", "gain_db", "label", "scale", "offset_x", "offset_y", "fade_in_ms", "fade_out_ms"}
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise ValueError("unsupported video clip fields: " + ", ".join(unknown))
    original = clip.model_copy(deep=True)
    try:
        if "start_ticks" in patch:
            # Timeline movement is an explicit BDF Studio interpretation of ACE's general
            # clip behavior; picture repositioning inside the video frame is not implied.
            raw = float(patch["start_ticks"])
            if not math.isfinite(raw):
                raise ValueError("start_ticks must be finite")
            clip.start_ticks = max(0, int(round(raw)))
        if "fade_in_ticks" in patch:
            raw = float(patch["fade_in_ticks"])
            if not math.isfinite(raw):
                raise ValueError("fade_in_ticks must be finite")
            clip.fade_in_ticks = max(0, int(round(raw)))
        if "fade_out_ticks" in patch:
            raw = float(patch["fade_out_ticks"])
            if not math.isfinite(raw):
                raise ValueError("fade_out_ticks must be finite")
            clip.fade_out_ticks = max(0, int(round(raw)))
        if "gain_db" in patch:
            value = float(patch["gain_db"])
            if not -60.0 <= value <= 12.0:
                raise ValueError("video clip gain must be within -60..+12 dB")
            clip.gain_db = value
        if "scale" in patch:
            value = float(patch["scale"])
            if not 0.25 <= value <= 4.0:
                raise ValueError("video picture scale must be within 0.25–4.0")
            clip.scale = value
        if "offset_x" in patch or "offset_y" in patch:
            x = float(patch.get("offset_x", clip.offset_x))
            y = float(patch.get("offset_y", clip.offset_y))
            if not -1.0 <= x <= 1.0:
                raise ValueError("video offset_x must be normalized within [-1, 1]")
            if not -1.0 <= y <= 1.0:
                raise ValueError("video offset_y must be normalized within [-1, 1]")
            clip.offset_x = x
            clip.offset_y = y
        for field in ("fade_in_ms", "fade_out_ms"):
            if field in patch:
                raw = float(patch[field])
                if not math.isfinite(raw):
                    raise ValueError(f"{field} must be finite")
                value = int(round(raw))
                if not 0 <= value <= 600000:
                    raise ValueError("video visual fade durations must be within 0–600000 ms")
                setattr(clip, field, value)
        if "label" in patch:
            clip.label = str(patch["label"]).strip()[:120]
        validate_video_track(project)
    except Exception:
        project.video_track.clip = original
        raise
    project.touch()
    return clip


def detach_video_audio(project: Project, media_root: Path) -> AudioClip:
    state = project.video_track
    clip = state.clip
    if clip is None:
        raise KeyError("video clip not found")
    if not clip.has_audio:
        raise ValueError("video contains no embedded audio stream")
    if clip.audio_detached and clip.detached_clip_id:
        raise ValueError("video audio is already detached")
    source = Path(clip.path)
    if not source.exists():
        raise ValueError("video media file is missing")
    media_root.mkdir(parents=True, exist_ok=True)
    safe_stem = sanitize_filename_component(Path(clip.label or source.stem).stem, fallback="video_audio")
    output = media_root / f"{new_id('videoaudio')}_{safe_stem}.wav"
    command = ["ffmpeg", "-y", "-v", "error", "-i", str(source), "-vn", "-ac", "2", "-acodec", "pcm_s16le", str(output)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, **subprocess_no_window_kwargs())
    except (OSError, subprocess.TimeoutExpired) as exc:
        output.unlink(missing_ok=True)
        raise ValueError("embedded video audio extraction failed") from exc
    if result.returncode != 0 or not output.exists():
        output.unlink(missing_ok=True)
        raise ValueError("embedded video audio extraction failed")
    track = project.add_track(
        Track(
            name=f"{clip.label or 'Video'} audio",
            type=TrackType.AUDIO,
            color="#46a3ff",
            volume=state.volume,
            mute=state.mute,
            solo=state.solo,
        )
    )
    audio_clip = AudioClip(
        path=str(output),
        start_ticks=clip.start_ticks,
        offset_ticks=int(clip.offset_ticks or 0),
        duration_ticks=clip.duration_ticks,
        fade_in_ticks=clip.fade_in_ticks,
        fade_out_ticks=clip.fade_out_ticks,
        gain_db=clip.gain_db,
        label=f"Detached audio — {clip.label or source.stem}",
    )
    track.clips.append(audio_clip)
    clip.audio_detached = True
    clip.detached_clip_id = audio_clip.id
    project.touch()
    return audio_clip

def reattach_video_audio(project: Project) -> VideoClip:
    """Re-enable embedded audio after validating the generated detached clip is unmodified.

    ACE documents detach/reattach but not edge semantics. BDF Studio conservatively reattaches
    only while the separated clip still matches the video timing/gain/fades, then removes
    that generated clip rather than risking doubled or silently divergent audio.
    """
    state = project.video_track
    clip = state.clip
    if clip is None:
        raise KeyError("video clip not found")
    if not clip.audio_detached or not clip.detached_clip_id:
        raise ValueError("video audio is not detached")
    located = None
    for track in project.tracks:
        for index, audio_clip in enumerate(track.clips):
            if audio_clip.id == clip.detached_clip_id:
                located = (track, index, audio_clip)
                break
        if located:
            break
    if located is None:
        raise ValueError("detached video audio clip is missing; cannot safely reattach")
    track, index, audio_clip = located
    mismatches = []
    for field in ("start_ticks", "duration_ticks", "fade_in_ticks", "fade_out_ticks", "gain_db"):
        if getattr(audio_clip, field) != getattr(clip, field):
            mismatches.append(field)
    if int(audio_clip.offset_ticks or 0) != int(clip.offset_ticks or 0):
        mismatches.append("offset_ticks")
    if audio_clip.disabled:
        mismatches.append("disabled")
    if audio_clip.warp_active or audio_clip.warp_markers or abs(float(audio_clip.warp_slide_seconds or 0.0)) > 1e-9:
        mismatches.append("warp")
    if audio_clip.processing_history:
        mismatches.append("processing_history")
    if abs(float(track.volume) - float(state.volume)) > 1e-6:
        mismatches.append("track_volume")
    if bool(track.mute) != bool(state.mute):
        mismatches.append("track_mute")
    if bool(track.solo) != bool(state.solo):
        mismatches.append("track_solo")
    if abs(float(track.pan)) > 1e-6:
        mismatches.append("track_pan")
    if track.effects:
        mismatches.append("track_effects")
    if track.sends or track.output_target != "master":
        mismatches.append("track_routing")
    if track.automation.volume or track.automation.pan:
        mismatches.append("track_automation")
    if mismatches:
        raise ValueError("detached video audio was edited (" + ", ".join(mismatches) + "); reattach would discard those edits")
    track.clips.pop(index)
    if not track.clips and not track.notes and not track.midi_clips and not track.vocal_clips and not track.breaths:
        project.tracks = [item for item in project.tracks if item.id != track.id]
    clip.audio_detached = False
    clip.detached_clip_id = None
    project.touch()
    return clip
