"""Durable freeze-state hashing and freshness semantics."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from bdf_studio.core.models import Project, Track
from bdf_studio.core.render_fingerprint import canonical_json, fnv1a64

LIVE_TRACK_KEYS = {
    "name",
    "color",
    "mute",
    "solo",
    "volume",
    "pan",
    "output_target",
    "sends",
    "midi_input_device_id",
    "midi_input_device_name",
    "midi_input_channel",
    "midi_input_mode",
    "midi_monitor_enabled",
    "created_by_job_id",
    "render_path",
    "render_revision",
    "render_fingerprint",
    "frozen",
}

class FrozenTrackLockError(ValueError):
    """Durable mutation rejected because a frozen track owns the edited source payload."""


RENDER_BOOKKEEPING_KEYS = {
    "render_path",
    "render_revision",
    "render_fingerprint",
    "render_preroll_seconds",
    "created_by_job_id",
    "updated_by_job_id",
}


def _strip_render_bookkeeping(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_render_bookkeeping(item)
            for key, item in value.items()
            if key not in RENDER_BOOKKEEPING_KEYS
        }
    if isinstance(value, list):
        return [_strip_render_bookkeeping(item) for item in value]
    return value


def freeze_source_payload(track: Track) -> dict[str, Any]:
    """Return the locked baked-source payload, excluding live mixer/render metadata."""
    payload = track.model_dump(mode="json")
    for key in LIVE_TRACK_KEYS:
        payload.pop(key, None)
    automation = payload.get("automation")
    if isinstance(automation, dict):
        # Volume/pan automation is downstream mix automation and intentionally remains live.
        automation["volume"] = []
        automation["pan"] = []
    return _strip_render_bookkeeping(payload)


def freeze_source_hash(track: Track) -> str:
    return fnv1a64(canonical_json(freeze_source_payload(track)))


def freeze_context_payload(project: Project) -> dict[str, Any]:
    return {
        "bpm": project.bpm,
        "ppq": project.ppq,
        "room_size": project.room_size,
        "tempo_map": [point.model_dump(mode="json") for point in project.normalized_tempo_map()],
        "signature_map": [point.model_dump(mode="json") for point in project.normalized_signature_map()],
    }


def freeze_context_hash(project: Project) -> str:
    return fnv1a64(canonical_json(freeze_context_payload(project)))


def resolve_media_path(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else Path.cwd() / path


def frozen_audio_clip(track: Track):
    state = track.frozen
    if state is None:
        return None
    return next((clip for clip in track.clips if clip.id == state.audio_clip_id), None)


def frozen_track_is_fresh(project: Project, track: Track) -> bool:
    """Whether the frozen PCM is the authoritative current source representation."""
    state = track.frozen
    if state is None:
        return False
    if state.context_hash != freeze_context_hash(project):
        return False
    if freeze_source_hash(track) != state.source_hash:
        return False
    clip = frozen_audio_clip(track)
    return bool(
        clip is not None
        and not clip.disabled
        and clip.path == state.audio_path
        and int(clip.start_ticks) == 0
        and resolve_media_path(state.audio_path).exists()
    )


def validate_frozen_tracks(project: Project) -> None:
    """Reject durable mutation of baked source payload while a track is frozen."""
    for track in project.tracks:
        state = track.frozen
        if state is None:
            continue
        if freeze_source_hash(track) != state.source_hash:
            raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before editing notes, clips, or effects")
        clip = frozen_audio_clip(track)
        if clip is None:
            raise FrozenTrackLockError(f"track '{track.name}' freeze cache clip is missing; unfreeze or re-freeze the track")


def strip_frozen_cache_clip(track: Track) -> None:
    """Remove the cache representation from a mutable copy without touching source clips."""
    state = track.frozen
    if state is None:
        return
    track.clips = [clip for clip in track.clips if clip.id != state.audio_clip_id]
