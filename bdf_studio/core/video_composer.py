"""Truthful local Video Composer music-scoring support.

ACE's commercial Video Composer uses proprietary visual understanding and third-party
sound generation. This module only exposes measurable local video signals and the real
ACE-Step text2music backend; it deliberately does not claim semantic frame understanding.
"""
from __future__ import annotations

import math
import subprocess
import time
from pathlib import Path
from typing import Any, Literal

import numpy as np

from bdf_studio.core.models import Project, new_id
from bdf_studio.core.platform_utils import subprocess_no_window_kwargs

MAX_SCORING_SECONDS = 180.0
MAX_FLASH_SCORING_SECONDS = 600.0
SESSIONS_KEY = "video_composer_sessions"


def video_composer_sessions(project: Project) -> list[dict[str, Any]]:
    raw = (project.metadata or {}).get(SESSIONS_KEY, [])
    if not isinstance(raw, list):
        return []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("video_composer_sessions entries must be objects")
    return raw


def save_video_composer_sessions(project: Project, sessions: list[dict[str, Any]]) -> None:
    metadata = dict(project.metadata or {})
    metadata[SESSIONS_KEY] = sessions
    project.metadata = metadata
    project.touch()


def create_video_composer_session(project: Project, title: str = "") -> dict[str, Any]:
    sessions = list(video_composer_sessions(project))
    session = {
        "id": new_id("vcsession"),
        "title": title.strip()[:80] or f"Session {len(sessions) + 1}",
        "created_at": time.time(),
        "updated_at": time.time(),
        "messages": [],
    }
    sessions.append(session)
    save_video_composer_sessions(project, sessions)
    return session


def get_video_composer_session(project: Project, session_id: str) -> dict[str, Any]:
    for session in video_composer_sessions(project):
        if session.get("id") == session_id:
            return session
    raise KeyError("video composer session not found")


def append_video_composer_message(
    project: Project,
    session_id: str,
    role: str,
    text: str,
    job_id: str | None = None,
    analysis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if role not in {"user", "assistant"}:
        raise ValueError("video composer role must be user or assistant")
    sessions = list(video_composer_sessions(project))
    for session in sessions:
        if session.get("id") == session_id:
            message = {
                "id": new_id("vcmessage"),
                "role": role,
                "text": text.strip(),
                "created_at": time.time(),
            }
            if job_id:
                message["job_id"] = job_id
            if analysis is not None:
                message["analysis"] = analysis
            session.setdefault("messages", []).append(message)
            session["updated_at"] = time.time()
            save_video_composer_sessions(project, sessions)
            return message
    raise KeyError("video composer session not found")


def _classification(value: float, low: float, high: float, labels: tuple[str, str, str]) -> str:
    if value < low:
        return labels[0]
    if value > high:
        return labels[2]
    return labels[1]


def resolve_video_composer_backend(
    backend: Literal["auto", "acestep", "flash"] = "auto",
    *,
    flash_client: Any | None = None,
) -> Literal["acestep", "flash"]:
    """Resolve ``backend='auto'`` consistently with RenderService music routing."""
    req = str(backend or "auto").strip().lower()
    if req == "flash":
        return "flash"
    if req == "acestep":
        return "acestep"
    from bdf_studio.engines.acemusic_flash import AceMusicFlashClient
    from bdf_studio.engines.fixture import fixture_enabled

    if fixture_enabled():
        return "acestep"
    client = flash_client if flash_client is not None else AceMusicFlashClient()
    try:
        if client.discover(force=False):
            return "flash"
    except Exception:
        pass
    return "acestep"


def analyze_video_motion(
    path: Path,
    start_seconds: float,
    duration_seconds: float,
    backend: Literal["auto", "acestep", "flash"] = "auto",
    *,
    flash_client: Any | None = None,
) -> dict[str, Any]:
    """Measure coarse brightness/color/motion signals from sampled video frames.

    This is deliberately a signal analysis, not semantic visual understanding. Scene
    changes are approximated from large mean RGB discontinuities in 1 fps samples.
    """
    if not path.exists():
        raise ValueError("video media file is missing")
    start = max(0.0, float(start_seconds))
    duration = float(duration_seconds)
    effective_backend = resolve_video_composer_backend(backend, flash_client=flash_client)
    max_seconds = MAX_FLASH_SCORING_SECONDS if effective_backend == "flash" else MAX_SCORING_SECONDS
    if not 1.0 <= duration <= max_seconds:
        if effective_backend == "flash":
            raise ValueError("Video Composer Flash scoring supports 1–600 seconds per cue")
        raise ValueError("Video Composer music scoring currently supports 1–180 seconds per cue because the local ACE-Step text2music backend is bounded to 180 seconds")
    command = [
        "ffmpeg", "-v", "error",
        "-ss", f"{start:.6f}", "-t", f"{duration:.6f}", "-i", str(path),
        "-vf", "fps=1,scale=16:16", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    result = subprocess.run(command, capture_output=True, timeout=60, **subprocess_no_window_kwargs())
    if result.returncode != 0 or not result.stdout:
        detail = (result.stderr or b"").decode("utf-8", errors="replace")[-240:]
        raise ValueError("video frame analysis failed" + (f": {detail}" if detail else ""))
    frame_size = 16 * 16 * 3
    usable = len(result.stdout) - (len(result.stdout) % frame_size)
    if usable < frame_size:
        raise ValueError("video frame analysis produced no frames")
    frames = np.frombuffer(result.stdout[:usable], dtype=np.uint8).reshape((-1, 16, 16, 3)).astype(np.float32) / 255.0
    flat = frames.reshape((frames.shape[0], -1, 3))
    brightness = float(flat.mean())
    spread = float((flat.max(axis=2) - flat.min(axis=2)).mean())
    warmth = float((flat[:, :, 0] - flat[:, :, 2]).mean())
    if len(flat) > 1:
        deltas = np.abs(flat[1:] - flat[:-1]).mean(axis=(1, 2))
    else:
        deltas = np.zeros(0, dtype=np.float32)
    motion = float(deltas.mean()) if len(deltas) else 0.0
    scene_indexes = np.where(deltas > 0.16)[0] if len(deltas) else np.array([], dtype=int)
    scene_times = [round(float(index + 1), 3) for index in scene_indexes[:24]]
    return {
        "analysis_kind": "bdf_studio_measurable_video_signals",
        "sample_fps": 1.0,
        "frames_analyzed": int(len(frames)),
        "source_start_seconds": round(start, 3),
        "duration_seconds": round(duration, 3),
        "brightness": round(brightness, 4),
        "brightness_class": _classification(brightness, 0.28, 0.62, ("dark", "balanced", "bright")),
        "color_spread": round(spread, 4),
        "color_class": _classification(spread, 0.08, 0.24, ("muted", "balanced", "colorful")),
        "warmth": round(warmth, 4),
        "palette_class": "warm" if warmth > 0.035 else ("cool" if warmth < -0.035 else "neutral"),
        "motion": round(motion, 4),
        "motion_class": _classification(motion, 0.018, 0.065, ("calm", "moderate", "dynamic")),
        "scene_change_count": int(len(scene_indexes)),
        "scene_change_times": scene_times,
    }


def video_composer_range(
    project: Project,
    use_loop: bool = False,
    backend: Literal["auto", "acestep", "flash"] = "auto",
    *,
    flash_client: Any | None = None,
) -> dict[str, Any]:
    clip = project.video_track.clip
    if clip is None:
        raise ValueError("Video Composer requires an imported video")
    if use_loop:
        raw = (project.metadata or {}).get("playback_loop") or {}
        if not isinstance(raw, dict):
            raise ValueError("invalid playback_loop range")
        try:
            raw_start = float(raw.get("start", -1))
            raw_end = float(raw.get("end", -1))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid playback_loop range") from exc
        if not math.isfinite(raw_start) or not math.isfinite(raw_end):
            raise ValueError("invalid playback_loop range")
        start_ticks = int(round(raw_start))
        end_ticks = int(round(raw_end))
        if end_ticks <= start_ticks:
            raise ValueError("draw a loop/time range before generating for a selected range")
        range_label = "loop range"
    else:
        start_ticks = clip.start_ticks
        end_ticks = clip.start_ticks + clip.duration_ticks
        range_label = "full video"
    if end_ticks <= start_ticks:
        raise ValueError("video scoring range must have positive duration")
    clip_end = clip.start_ticks + clip.duration_ticks
    if end_ticks <= clip.start_ticks or start_ticks >= clip_end:
        raise ValueError("selected scoring range does not overlap the video")
    duration_seconds = project.tick_duration_seconds(start_ticks, end_ticks - start_ticks)
    effective_backend = resolve_video_composer_backend(backend, flash_client=flash_client)
    max_seconds = MAX_FLASH_SCORING_SECONDS if effective_backend == "flash" else MAX_SCORING_SECONDS
    if duration_seconds < 1.0:
        raise ValueError("video scoring range must be at least 1 second")
    if duration_seconds > max_seconds:
        if effective_backend == "flash":
            raise ValueError("video scoring range exceeds ACE Music v1 Flash's 600-second limit; score a shorter cue instead of silently truncating")
        raise ValueError("video scoring range exceeds the local ACE-Step 180-second text2music limit; score a shorter cue instead of silently truncating")
    analysis_start_ticks = max(start_ticks, clip.start_ticks)
    analysis_end_ticks = min(end_ticks, clip_end)
    source_offset_seconds = (
        project.seconds_between_ticks(clip.start_ticks - int(clip.offset_ticks), clip.start_ticks)
        if clip.offset_ticks
        else 0.0
    )
    timeline_offset = project.seconds_between_ticks(clip.start_ticks, analysis_start_ticks)
    analysis_duration = project.tick_duration_seconds(analysis_start_ticks, analysis_end_ticks - analysis_start_ticks)
    analysis_duration = min(analysis_duration, max(0.0, clip.duration_seconds - source_offset_seconds - timeline_offset))
    if analysis_duration < 1.0:
        raise ValueError("video overlap inside the scoring range is shorter than 1 second")
    return {
        "start_ticks": int(start_ticks),
        "end_ticks": int(end_ticks),
        "duration_seconds": float(duration_seconds),
        "range_label": range_label,
        "analysis_source_start_seconds": float(source_offset_seconds + timeline_offset),
        "analysis_duration_seconds": float(analysis_duration),
        "partial_video_overlap": analysis_start_ticks != start_ticks or analysis_end_ticks != end_ticks,
        "resolved_backend": effective_backend,
    }


def compose_video_music_caption(user_prompt: str, analysis: dict[str, Any], prior_prompts: list[str] | None = None) -> str:
    prompt = " ".join(str(user_prompt or "").split())
    if not prompt:
        raise ValueError("describe the music you want before generating")
    if len(prompt) > 900:
        raise ValueError("video composer prompt must be 900 characters or fewer")
    scene_text = f"about {analysis['scene_change_count']} visible scene changes"
    prior = [str(item).strip()[:120] for item in (prior_prompts or []) if str(item).strip()]
    refinement_context = ""
    if prior:
        refinement_context = "Session refinement context: earlier creative directions were " + " / ".join(prior[-4:]) + ". The current direction may refine those ideas or request a new cue. "
    return (
        "Instrumental video score, no vocals. "
        f"Creative direction: {prompt}. "
        + refinement_context +
        "Use only these measurable local video signals as context, not invented semantic scene understanding: "
        f"{analysis['duration_seconds']:.1f} seconds analyzed at 1 fps, {scene_text}, "
        f"{analysis['brightness_class']} brightness, {analysis['motion_class']} motion, "
        f"{analysis['color_class']} color, {analysis['palette_class']} palette. "
        "Write coherent underscore whose intensity follows the overall measured energy arc."
    )


def prepare_video_music_scoring(
    project: Project,
    prompt: str,
    use_loop: bool = False,
    prior_prompts: list[str] | None = None,
    backend: Literal["auto", "acestep", "flash"] = "auto",
    *,
    flash_client: Any | None = None,
) -> dict[str, Any]:
    clip = project.video_track.clip
    if clip is None:
        raise ValueError("Video Composer requires an imported video")
    effective_backend = resolve_video_composer_backend(backend, flash_client=flash_client)
    scoring_range = video_composer_range(project, use_loop, backend=effective_backend)
    analysis = analyze_video_motion(
        Path(clip.path),
        scoring_range["analysis_source_start_seconds"],
        scoring_range["analysis_duration_seconds"],
        backend=effective_backend,
    )
    caption = compose_video_music_caption(prompt, analysis, prior_prompts)
    return {
        "caption": caption,
        "start_ticks": scoring_range["start_ticks"],
        "duration_seconds": scoring_range["duration_seconds"],
        "range_label": scoring_range["range_label"],
        "analysis": analysis,
        "partial_video_overlap": scoring_range["partial_video_overlap"],
        "backend": backend,
        "resolved_backend": effective_backend,
    }


def record_video_composer_generation(project: Project, session_id: str, prompt: str, prepared: dict[str, Any], job_id: str) -> dict[str, Any]:
    """Append truthful user/assistant chat entries atomically for one queued scoring job."""
    overlap_note = " The scoring range only partially overlaps the video; analysis used the overlapping video portion while the generated clip keeps the exact selected musical range." if prepared["partial_video_overlap"] else ""
    backend = str(prepared.get("resolved_backend") or prepared.get("backend") or "auto")
    backend_label = "ACE Music v1 Flash" if backend == "flash" else ("ACE-Step 1.5" if backend == "acestep" else "ACE Music v1 Flash (if local service running) or ACE-Step")
    assistant_text = (
        f"Queued a real {backend_label} instrumental music cue for the {prepared['range_label']} "
        f"({prepared['duration_seconds']:.2f}s at tick {prepared['start_ticks']}). "
        "Local analysis measured brightness, color, motion, and large frame discontinuities; "
        "it does not perform semantic frame understanding or third-party sound-effect generation. "
        "Because ACE does not document exact refinement replacement semantics, each generation creates a new editable clip."
        + overlap_note
    )
    import copy

    sessions = copy.deepcopy(video_composer_sessions(project))
    target = next((session for session in sessions if session.get("id") == session_id), None)
    if target is None:
        raise KeyError("video composer session not found")
    now = time.time()
    user_message = {
        "id": new_id("vcmessage"),
        "role": "user",
        "text": str(prompt).strip(),
        "created_at": now,
    }
    assistant_message: dict[str, Any] = {
        "id": new_id("vcmessage"),
        "role": "assistant",
        "text": assistant_text.strip(),
        "created_at": now,
    }
    if job_id:
        assistant_message["job_id"] = job_id
    if prepared.get("analysis") is not None:
        assistant_message["analysis"] = prepared["analysis"]
    target.setdefault("messages", []).extend([user_message, assistant_message])
    target["updated_at"] = now
    save_video_composer_sessions(project, sessions)
    return get_video_composer_session(project, session_id)
