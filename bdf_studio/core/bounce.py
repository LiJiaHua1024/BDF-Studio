"""Bounce-in-Place project operations."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from bdf_studio.core.audio import cleanup_superseded_generated_wav, read_audio, write_wav
from bdf_studio.core.effects import apply_room_effect
from bdf_studio.core.freeze import strip_frozen_cache_clip
from bdf_studio.core.freeze_ops import (
    FREEZE_SAMPLE_RATE,
    require_freeze_source_ready,
    sum_source_buffers_preserve_channels,
)
from bdf_studio.core.models import AudioClip, Project, Track, TrackType, new_id
from bdf_studio.exporters.master import _track_audio_buffers

BOUNCE_SAMPLE_RATE = FREEZE_SAMPLE_RATE
SOURCE_TYPES = {TrackType.VOCAL, TrackType.MIDI, TrackType.AI_INSTRUMENT, TrackType.AUDIO, TrackType.ACCOMPANIMENT}


def _track_copy_for_bounce_render(track: Track) -> Track:
    source = track.model_copy(deep=True)
    strip_frozen_cache_clip(source)
    source.frozen = None
    source.effects = []
    source.room_x = 0.0
    source.room_distance = 0.0
    return source


def render_bounce_source(project: Project, track: Track, sample_rate: int = BOUNCE_SAMPLE_RATE) -> np.ndarray:
    """Render timeline-positioned source audio without track room/inserts/fader/pan."""
    if track.type not in SOURCE_TYPES:
        raise ValueError("bounce-in-place requires a vocal, MIDI, AI instrument, audio, or accompaniment track")
    if track.type in {TrackType.VOCAL, TrackType.AI_INSTRUMENT}:
        require_freeze_source_ready(project, track)
    render_track = _track_copy_for_bounce_render(track)
    buffers = _track_audio_buffers(project, render_track, sample_rate, apply_track_mixdown=False, preserve_tail=True)
    if not buffers:
        raise ValueError("selected source has no audible audio to bounce")
    mixed = sum_source_buffers_preserve_channels(buffers, sample_rate)
    if not len(mixed) or not np.isfinite(mixed).all():
        raise ValueError("bounce render produced invalid audio")
    return mixed.astype(np.float32, copy=False)


def _find_source_clip(track: Track, clip_id: str) -> tuple[str, Any] | None:
    for clip in track.clips:
        if clip.id == clip_id:
            return "audio", clip
    for clip in track.midi_clips or []:
        if clip.id == clip_id:
            return "midi", clip
    for clip in track.vocal_clips or []:
        if clip.id == clip_id:
            return "vocal", clip
    return None


def _clip_end(clip: Any) -> int:
    duration = getattr(clip, "duration_ticks", None)
    if duration is None or int(duration) <= 0:
        raise ValueError("bounce-in-place requires clips with measured finite durations")
    return int(clip.start_ticks) + int(duration)


def _active_source_intervals(track: Track) -> list[tuple[int, int, str, str]]:
    intervals: list[tuple[int, int, str, str]] = []
    frozen_cache_id = track.frozen.audio_clip_id if track.frozen else None
    for kind, clips in (
        ("audio", track.clips),
        ("midi", track.midi_clips or []),
        ("vocal", track.vocal_clips or []),
    ):
        for clip in clips:
            if clip.id == frozen_cache_id or getattr(clip, "disabled", False):
                continue
            duration = getattr(clip, "duration_ticks", None)
            if duration is None or int(duration) <= 0:
                # Conservatively treat unmeasured audio as extending beyond every later point.
                end = 2**62
            else:
                end = int(clip.start_ticks) + int(duration)
            intervals.append((int(clip.start_ticks), end, kind, clip.id))
    return intervals


def _validate_selected_clip(track: Track, clip_id: str) -> tuple[str, Any, int, int]:
    found = _find_source_clip(track, clip_id)
    if found is None:
        raise ValueError("clip not found on selected track")
    kind, clip = found
    if track.frozen and clip_id == track.frozen.audio_clip_id:
        raise ValueError("bounce the frozen source track as a whole or unfreeze before selecting score clips")
    if track.frozen:
        raise ValueError("unfreeze the track before bouncing an individual source clip, or bounce the frozen track as a whole")
    if getattr(clip, "disabled", False):
        raise ValueError("enable the selected clip before bouncing it")
    start = int(clip.start_ticks)
    end = _clip_end(clip)
    if end <= start:
        raise ValueError("selected clip resolves to an empty bounce range")
    for other_start, other_end, _other_kind, other_id in _active_source_intervals(track):
        if other_id == clip_id:
            continue
        if start < other_end and end > other_start:
            raise ValueError("selected clip overlaps another active source clip; bounce the whole track or move the overlap first")
    return kind, clip, start, end


def _slice_clip_range(project: Project, mixed: np.ndarray, start_ticks: int, end_ticks: int, sample_rate: int) -> np.ndarray:
    start_sample = int(round(project.ticks_to_seconds(start_ticks) * sample_rate))
    end_sample = int(round(project.ticks_to_seconds(end_ticks) * sample_rate))
    if end_sample <= start_sample:
        raise ValueError("selected clip resolves to an empty audio range")
    channels = mixed.shape[1] if mixed.ndim == 2 else 2
    if len(mixed) < end_sample:
        padding = np.zeros((end_sample - len(mixed), channels), dtype=np.float32)
        mixed = np.concatenate([mixed, padding], axis=0) if len(mixed) else padding
    bounced = np.array(mixed[start_sample:end_sample], dtype=np.float32, copy=True)
    if not len(bounced) or not np.isfinite(bounced).all():
        raise ValueError("bounce produced invalid audio")
    return bounced


def _mask_bounced_range_in_render(
    project: Project,
    render_path: Path,
    start_ticks: int,
    end_ticks: int,
    output_dir: Path,
) -> Path | None:
    """Create a render copy with [start_ticks, end_ticks) silenced so remaining clips stay audible without doubling."""
    if not render_path.exists():
        return None
    try:
        data, sr = read_audio(render_path)
    except Exception:
        return None
    if data.ndim == 1:
        data = data[:, None]
    masked = np.array(data, dtype=np.float32, copy=True)
    start_sample = max(0, int(round(project.ticks_to_seconds(start_ticks) * sr)))
    end_sample = min(len(masked), int(round(project.ticks_to_seconds(end_ticks) * sr)))
    if end_sample > start_sample:
        ramp = min(max(1, int(round(0.002 * sr))), (end_sample - start_sample) // 2)
        if ramp > 0:
            fade_out = np.linspace(1.0, 0.0, ramp, dtype=np.float32)[:, None]
            fade_in = np.linspace(0.0, 1.0, ramp, dtype=np.float32)[:, None]
            masked[start_sample:start_sample + ramp] *= fade_out
            masked[start_sample + ramp:end_sample - ramp] = 0.0
            masked[end_sample - ramp:end_sample] *= fade_in
        else:
            masked[start_sample:end_sample] = 0.0
    output_dir.mkdir(parents=True, exist_ok=True)
    out = output_dir / f"bounce-remaining-{new_id('track')}.wav"
    write_wav(out, masked, sr, normalize=False)
    return out


def _remove_selected_source(
    project: Project,
    track: Track,
    kind: str,
    clip: Any,
    output_dir: Path,
) -> None:
    superseded_path: str | None = None
    if kind == "audio":
        superseded_path = getattr(clip, "path", None)
        track.clips = [item for item in track.clips if item.id != clip.id]
    elif kind == "midi":
        track.midi_clips = [item for item in (track.midi_clips or []) if item.id != clip.id]
    elif kind == "vocal":
        clip_start = int(clip.start_ticks)
        clip_end = int(clip.end_ticks)
        track.vocal_clips = [item for item in (track.vocal_clips or []) if item.id != clip.id]
        track.notes = [note for note in track.notes if note.clip_id != clip.id]
        track.breaths = [breath for breath in track.breaths if not clip_start <= int(breath.start_ticks) < clip_end]

    has_remaining_rendered_source = (
        (kind == "vocal" and bool(track.vocal_clips or track.notes))
        or (kind == "midi" and track.type == TrackType.AI_INSTRUMENT and bool(track.midi_clips))
    )
    previous_render_path = track.render_path
    if has_remaining_rendered_source and previous_render_path:
        raw_path = Path(str(previous_render_path))
        resolved_render = raw_path if raw_path.is_absolute() else Path.cwd() / raw_path
        clip_start = int(clip.start_ticks)
        clip_end = int(clip.end_ticks) if hasattr(clip, "end_ticks") else int(clip.start_ticks) + int(clip.duration_ticks)
        masked = _mask_bounced_range_in_render(project, resolved_render, clip_start, clip_end, output_dir)
        if masked is not None:
            track.render_path = str(masked)
            track.render_fingerprint = None
            track.render_revision = max(1, int(track.render_revision or 0) + 1)
            cleanup_superseded_generated_wav(project, previous_render_path, managed_dir=output_dir)
        else:
            track.render_path = None
            track.render_fingerprint = None
            track.render_revision = 0
    else:
        track.render_path = None
        track.render_fingerprint = None
        track.render_revision = 0
        if previous_render_path:
            cleanup_superseded_generated_wav(project, previous_render_path, managed_dir=output_dir)
    if superseded_path:
        cleanup_superseded_generated_wav(project, superseded_path, managed_dir=output_dir)


def _remove_whole_track_source(track: Track) -> None:
    strip_frozen_cache_clip(track)
    track.frozen = None
    track.notes = []
    track.breaths = []
    track.vocal_clips = []
    track.midi_clips = []
    track.clips = []
    track.render_path = None
    track.render_fingerprint = None
    track.render_revision = 0


def _copy_mixdown_chain(source: Track, destination: Track) -> None:
    destination.volume = source.volume
    destination.pan = source.pan
    destination.mute = source.mute
    destination.solo = source.solo
    destination.output_target = source.output_target
    destination.sends = [send.model_copy(deep=True, update={"id": new_id("send")}) for send in source.sends]
    destination.effects = [effect.model_copy(deep=True, update={"id": new_id("fx")}) for effect in source.effects]
    destination.room_x = source.room_x
    destination.room_distance = source.room_distance
    destination.automation = source.automation.model_copy(deep=True)
    for lane in ("pitch_cents", "dynamic", "air", "falsetto", "tension", "energy", "gender"):
        setattr(destination.automation, lane, [])


def bounce_track_in_place(
    project: Project,
    track_id: str,
    output_dir: Path,
    *,
    clip_id: str | None = None,
    destination: str = "replace",
    sample_rate: int = BOUNCE_SAMPLE_RATE,
) -> tuple[Track, Track, AudioClip, Path]:
    """Bounce a selected clip or whole track into one standard editable PCM audio clip."""
    if destination not in {"replace", "new_track"}:
        raise ValueError("bounce destination must be replace or new_track")
    track = project.track(track_id)
    if track.type not in SOURCE_TYPES:
        raise ValueError("bounce-in-place requires a vocal, MIDI, AI instrument, audio, or accompaniment track")
    selected: tuple[str, Any, int, int] | None = None
    if clip_id:
        selected = _validate_selected_clip(track, clip_id)
    mixed = render_bounce_source(project, track, sample_rate)
    if selected is not None:
        kind, source_clip, start_ticks, end_ticks = selected
        bounced = _slice_clip_range(project, mixed, start_ticks, end_ticks, sample_rate)
        duration_ticks = end_ticks - start_ticks
        label = f"Bounce — {getattr(source_clip, 'label', None) or getattr(source_clip, 'name', None) or track.name}"
    else:
        kind = "track"
        source_clip = None
        start_ticks = 0
        bounced = mixed
        duration_ticks = max(1, int(math.ceil(project.seconds_to_ticks_float(len(mixed) / float(sample_rate)))))
        label = f"Bounce — {track.name}"

    bake_room = (
        destination == "new_track"
        and track.type == TrackType.VOCAL
        and (abs(float(track.room_x)) > 1e-9 or float(track.room_distance) > 1e-9)
    )
    if bake_room:
        bounced = apply_room_effect(
            bounced,
            sample_rate,
            project.room_size,
            track.room_x,
            track.room_distance,
            track.type,
            preserve_tail=(selected is None),
        )
        if selected is None:
            duration_ticks = max(1, int(math.ceil(project.seconds_to_ticks_float(len(bounced) / float(sample_rate)))))

    peak = float(np.max(np.abs(bounced))) if bounced.size else 0.0
    headroom_meta: dict[str, float] = {}
    if peak > 1.0:
        scale = 0.98 / peak
        bounced = (bounced * scale).astype(np.float32, copy=False)
        headroom_meta = {
            "peak_scaled_from": round(peak, 6),
            "peak_headroom_attenuation_db": round(20.0 * math.log10(scale), 4),
        }

    baked_list = ["source_render", "clip_gain", "clip_fades", "source_crossfades", "rendered_warp_or_processing_proxy"]
    not_baked_list = ["track_room_effect", "track_insert_effects", "track_volume", "track_pan", "track_mix_automation", "send_bus_master_processing"]
    if bake_room:
        baked_list.append("track_room_effect")
        not_baked_list.remove("track_room_effect")

    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"bounce-{new_id('clip')}.wav"
    write_wav(output, bounced, sample_rate, normalize=False)
    bounce_clip = AudioClip(
        path=str(output),
        start_ticks=start_ticks,
        duration_ticks=duration_ticks,
        offset_ticks=0,
        label=label,
        color=track.color,
        processing_history=[{
            "operation": "bounce_in_place",
            "source_clip_id": clip_id,
            "destination": destination,
            "sample_rate": sample_rate,
            "baked": baked_list,
            "not_baked": not_baked_list,
            **headroom_meta,
        }],
    )

    if selected is not None:
        _remove_selected_source(project, track, kind, source_clip, output_dir)
    else:
        previous_paths = [c.path for c in track.clips]
        if track.frozen is not None:
            previous_paths.append(track.frozen.audio_path)
        if track.render_path:
            previous_paths.append(track.render_path)
        _remove_whole_track_source(track)
        for old_path in previous_paths:
            cleanup_superseded_generated_wav(project, old_path, managed_dir=output_dir)

    if destination == "replace":
        destination_track = track
    else:
        destination_track = Track(name=f"{track.name} — Bounce", type=TrackType.AUDIO, color=track.color)
        _copy_mixdown_chain(track, destination_track)
        if bake_room:
            destination_track.room_x = 0.0
            destination_track.room_distance = 0.0
        index = project.tracks.index(track)
        project.tracks.insert(index + 1, destination_track)
    destination_track.clips.append(bounce_clip)
    destination_track.clips.sort(key=lambda item: (item.start_ticks, item.id))
    return track, destination_track, bounce_clip, output
