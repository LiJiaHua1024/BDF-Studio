"""Offline Freeze/Unfreeze project operations."""
from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path

import numpy as np

from bdf_studio.core.audio import (
    cleanup_or_defer_superseded_generated_wav,
    downmix_to_stereo,
    write_wav,
)
from bdf_studio.core.freeze import (
    freeze_context_hash,
    freeze_source_hash,
    strip_frozen_cache_clip,
)
from bdf_studio.core.models import AudioClip, FrozenTrackState, Project, Track, TrackType, new_id
from bdf_studio.core.render_fingerprint import instrument_render_input_hash, vocal_render_input_hash
from bdf_studio.core.vocal_rendering import independent_vocal_clip_render_sources
from bdf_studio.exporters.master import _track_audio_buffers, resample_linear

FREEZE_SAMPLE_RATE = 48000
FREEZE_TYPES = {TrackType.VOCAL, TrackType.MIDI, TrackType.AI_INSTRUMENT}


def _path_exists(path_value: str | None) -> bool:
    if not path_value:
        return False
    path = Path(path_value)
    return (path if path.is_absolute() else Path.cwd() / path).exists()


def require_freeze_source_ready(project: Project, track: Track) -> None:
    """Require the same audible source that playback/export would use, without hidden neural synthesis."""
    if track.type not in FREEZE_TYPES:
        raise ValueError("freeze is available for vocal, AI instrument, and MIDI tracks")
    if track.type == TrackType.VOCAL and track.active_vocal_notes():
        independent = independent_vocal_clip_render_sources(project, track)
        whole_render_fresh = bool(
            track.render_path
            and _path_exists(track.render_path)
            and track.render_fingerprint
            and track.render_fingerprint == vocal_render_input_hash(project, track)
        )
        if independent is None and not whole_render_fresh:
            raise ValueError("render the current vocal track before freezing; stale or missing neural audio cannot be frozen")
    if track.type == TrackType.AI_INSTRUMENT and any(not clip.disabled and clip.notes for clip in track.midi_clips):
        fresh = bool(
            track.render_path
            and _path_exists(track.render_path)
            and track.render_fingerprint
            and track.render_fingerprint == instrument_render_input_hash(project, track)
        )
        if not fresh:
            raise ValueError("render the current AI instrument track before freezing; stale or missing neural audio cannot be frozen")


def sum_source_buffers_preserve_channels(buffers: list[tuple[np.ndarray, int]], sample_rate: int) -> np.ndarray:
    """Sum source buffers without changing mono/stereo panner semantics.

    WebAudio/offline stereo panning intentionally treats a mono source differently
    from an already duplicated stereo pair at center pan. Freeze/bounce files are
    downstream of that decision, so they must preserve the rendered source channel
    count instead of blindly converting every mono source into a louder stereo file.
    """
    prepared: list[np.ndarray] = []
    max_len = 0
    multichannel = False
    for data, source_rate in buffers:
        if source_rate != sample_rate:
            data = resample_linear(data, source_rate, sample_rate)
        if data.ndim == 1:
            data = data[:, None]
        data = np.asarray(data, dtype=np.float32)
        prepared.append(data)
        multichannel = multichannel or data.shape[1] > 1
        max_len = max(max_len, len(data))
    channels = 2 if multichannel else 1
    mixed = np.zeros((max_len, channels), dtype=np.float32)
    for data in prepared:
        if data.shape[1] == channels:
            chunk = data
        elif channels == 2 and data.shape[1] == 1:
            chunk = data.repeat(2, axis=1)
        elif channels == 2 and data.shape[1] > 2:
            chunk = downmix_to_stereo(data)
        else:
            chunk = data[:, :channels]
        mixed[:len(chunk)] += chunk
    return mixed


def _track_copy_for_freeze_render(track: Track) -> Track:
    source = track.model_copy(deep=True)
    strip_frozen_cache_clip(source)
    source.frozen = None
    return source


def render_freeze_audio(project: Project, track: Track, output_dir: Path, sample_rate: int = FREEZE_SAMPLE_RATE) -> tuple[np.ndarray, Path]:
    """Render source+room/inserts, excluding downstream fader/pan and routing."""
    require_freeze_source_ready(project, track)
    render_track = _track_copy_for_freeze_render(track)
    buffers = _track_audio_buffers(project, render_track, sample_rate, apply_track_mixdown=False, preserve_tail=True)
    if not buffers:
        raise ValueError("track has no audible source audio to freeze")
    mixed = sum_source_buffers_preserve_channels(buffers, sample_rate)
    if not len(mixed) or not np.isfinite(mixed).all():
        raise ValueError("freeze render produced invalid audio")
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"freeze-{new_id('track')}.wav"
    write_wav(output, mixed, sample_rate, normalize=False)
    return mixed, output


def freeze_track(
    project: Project,
    track_id: str,
    output_dir: Path,
    sample_rate: int = FREEZE_SAMPLE_RATE,
    defer_cleanup: Callable[[Path], None] | None = None,
) -> tuple[Track, AudioClip, Path]:
    """Freeze one track in-place while preserving its original editable source payload."""
    track = project.track(track_id)
    previous_freeze_path = track.frozen.audio_path if track.frozen is not None else None
    mixed, output = render_freeze_audio(project, track, output_dir, sample_rate)
    strip_frozen_cache_clip(track)
    seconds = len(mixed) / float(sample_rate)
    duration_ticks = max(1, int(math.ceil(project.seconds_to_ticks_float(seconds))))
    clip = AudioClip(
        path=str(output),
        start_ticks=0,
        duration_ticks=duration_ticks,
        offset_ticks=0,
        label=f"Frozen — {track.name}",
        color=track.color,
        processing_history=[{
            "operation": "freeze",
            "sample_rate": sample_rate,
            "baked": ["source_render", "room_effect", "insert_effects"],
            "not_baked": ["track_mute", "track_solo", "track_volume", "track_pan", "track_volume_pan_automation", "send_bus_master_processing"],
        }],
    )
    track.clips.append(clip)
    track.clips.sort(key=lambda item: (item.start_ticks, item.id))
    track.frozen = FrozenTrackState(
        audio_path=str(output),
        audio_clip_id=clip.id,
        sample_rate=sample_rate,
        duration_ticks=duration_ticks,
        source_hash="",
        context_hash=freeze_context_hash(project),
    )
    track.frozen.source_hash = freeze_source_hash(track)
    if previous_freeze_path and str(previous_freeze_path) != str(output):
        cleanup_or_defer_superseded_generated_wav(project, previous_freeze_path, defer_cleanup=defer_cleanup)
    return track, clip, output


def unfreeze_track(project: Project, track_id: str, defer_cleanup: Callable[[Path], None] | None = None) -> Track:
    track = project.track(track_id)
    if track.frozen is None:
        raise ValueError("track is not frozen")
    previous_freeze_path = track.frozen.audio_path
    strip_frozen_cache_clip(track)
    track.frozen = None
    cleanup_or_defer_superseded_generated_wav(project, previous_freeze_path, defer_cleanup=defer_cleanup)
    return track
