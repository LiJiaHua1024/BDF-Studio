"""Validated high-level project editing operations shared by CLI and MCP."""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
from pathlib import Path
from typing import Any

from bdf_studio.core.freeze import (
    FrozenTrackLockError,
    strip_frozen_cache_clip,
    validate_frozen_tracks,
)
from bdf_studio.core.instruments import validate_instrument_name
from bdf_studio.core.midi_clips import (
    control_value_at,
    normalize_controller_key,
    slice_controller_curves,
    validate_midi_clip_fades,
)
from bdf_studio.core.models import (
    CLIP_VOCAL_CONTROL_LANES,
    AudioClip,
    Breath,
    BusTrack,
    ChordClip,
    ChordEvent,
    EffectInstance,
    EnvelopePoint,
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Note,
    Phoneme,
    PitchPoint,
    Project,
    SendRoute,
    TempoPoint,
    TimeSignature,
    TimeSignaturePoint,
    Track,
    TrackType,
    Vibrato,
    VocalAutomation,
    VocalClip,
    clear_orphaned_media_render_path,
    effective_note_language,
    new_id,
)
from bdf_studio.core.payload_validation import validate_payload_object_fields
from bdf_studio.core.phonemes import (
    ensure_note_phonemes,
    ensure_ordered_note_phonemes,
    phonemes_for_text,
    track_allows_flexible_phoneme_timing,
)
from bdf_studio.core.routing import cleanup_bus_references, validate_project_routing
from bdf_studio.core.timing import validate_absolute_beat_anchor
from bdf_studio.core.video import validate_video_track

AUTOMATION_KEYS = {"pitch_cents", "dynamic", "air", "falsetto", "tension", "energy", "gender", "volume", "pan"}


def validate_project_summary(project: Project) -> tuple[dict[str, Any], bool]:
    """Validate/prepare note phonemes and report whether durable note state changed."""
    before = project.model_dump(mode="json")
    result: dict[str, Any] = {"project": project.id, "tracks": []}
    for track in project.tracks:
        flexible = track_allows_flexible_phoneme_timing(track)
        ensure_ordered_note_phonemes(
            track.notes,
            lambda note, track=track: effective_note_language(note, track),
            lambda note: project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0,
            require_beat_anchor=not flexible,
        )
        anchors = (
            []
            if flexible
            else validate_absolute_beat_anchor(track.notes, project.ppq, project.bpm, project=project)
        )
        result["tracks"].append({"track": track.id, "notes": len(track.notes), "anchors": len(anchors)})
    return result, before != project.model_dump(mode="json")


def validate_project(project: Project) -> None:
    validate_project_routing(project)
    validate_frozen_tracks(project)
    for track in project.tracks:
        for automation in [track.automation, *[clip.automation for clip in track.vocal_clips or []]]:
            for point in automation.pitch_cents:
                if point.value < -600 or point.value > 600:
                    raise ValueError("pitch_cents values must be within ±600 cents")
                if point.absolute_pitch is not None and not 0.0 <= point.absolute_pitch <= 127.0:
                    raise ValueError("pitch_cents absolute_pitch values must be valid MIDI pitches in [0, 127]")
    for track in project.vocal_tracks():
        if track.vocal_clips:
            ordered_clips = sorted(track.vocal_clips, key=lambda c: (c.start_ticks, c.id))
            for prev_clip, next_clip in zip(ordered_clips, ordered_clips[1:], strict=False):
                if next_clip.start_ticks < prev_clip.start_ticks + prev_clip.duration_ticks:
                    raise ValueError("vocal clips may not overlap on a monophonic vocal track")
            clip_by_id = {clip.id: clip for clip in ordered_clips}
            for note in track.notes:
                if note.clip_id and note.clip_id in clip_by_id:
                    owner = clip_by_id[note.clip_id]
                    if note.start_ticks < owner.start_ticks or note.end_ticks > owner.end_ticks:
                        expanded_start = min(owner.start_ticks, note.start_ticks)
                        expanded_end = max(owner.end_ticks, note.end_ticks)
                        for other in ordered_clips:
                            if other.id == owner.id:
                                continue
                            if expanded_start < other.end_ticks and expanded_end > other.start_ticks:
                                raise ValueError("note extends outside its vocal clip into an adjacent vocal clip")
        flexible = track_allows_flexible_phoneme_timing(track)
        ordered = sorted(track.notes, key=lambda note: (note.start_ticks, note.pitch, note.id))
        for previous, following in zip(ordered, ordered[1:], strict=False):
            if following.start_ticks < previous.start_ticks + previous.duration_ticks:
                raise ValueError("vocal notes may not overlap on a monophonic track; trim or move the conflicting note")
        ensure_ordered_note_phonemes(
            track.notes,
            lambda note, track=track: effective_note_language(note, track),
            lambda note: project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0,
            require_beat_anchor=not flexible,
        )
        if not flexible:
            validate_absolute_beat_anchor(track.notes, project.ppq, project.bpm, project=project)


_TRACK_PATCH_FIELDS = {
    "name", "color", "language", "mute", "solo", "volume", "pan",
    "midi_channel", "midi_program", "midi_input_device_id", "midi_input_device_name", "midi_input_channel", "midi_input_mode", "midi_monitor_enabled", "room_x", "room_distance", "openutau_singer", "openutau_phonemizer", "instrument_name", "instrument_backend", "voice_id", "reference_voice_path", "vocal_control_mode", "vocal_pitch_shift", "vocal_auto_shift", "vocal_engine", "diffsinger_voicebank_id", "diffsinger_vocoder_id", "diffsinger_speaker_mix", "diffsinger_steps", "diffsinger_quality", "diffsinger_depth", "diffsinger_language", "output_target", "sends", "automation",
}
_AUTOMATION_UNIT_LANES = frozenset({"dynamic", "air", "falsetto", "tension", "energy", "gender"})
_ALL_AUTOMATION_LANES = _AUTOMATION_UNIT_LANES | frozenset({"pitch_cents", "volume", "pan"})


def _validated_automation_patch(existing: VocalAutomation, patch_value: Any) -> VocalAutomation:
    if not isinstance(patch_value, dict):
        raise ValueError("automation patch must be an object mapping lane names to point lists")
    unknown_lanes = sorted(set(patch_value) - _ALL_AUTOMATION_LANES)
    if unknown_lanes:
        raise ValueError("unsupported automation lanes: " + ", ".join(unknown_lanes))
    merged = existing.model_dump(mode="python")
    for lane, raw_points in patch_value.items():
        if not isinstance(raw_points, list):
            raise ValueError(f"automation lane '{lane}' must be a list of points")
        cleaned_points: list[dict[str, Any]] = []
        for point in raw_points:
            if isinstance(point, EnvelopePoint):
                pt_dict = point.model_dump(mode="python")
            elif isinstance(point, dict):
                pt_dict = dict(point)
            else:
                raise ValueError(f"invalid automation point in lane '{lane}'")
            raw_ticks = pt_dict.get("ticks", -1)
            raw_val = pt_dict.get("value", 0.0)
            if isinstance(raw_ticks, bool) or isinstance(raw_val, bool):
                raise ValueError(f"invalid boolean automation value in lane '{lane}'")
            try:
                ticks = int(raw_ticks)
                val = float(raw_val)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid numeric automation value in lane '{lane}': {exc}") from exc
            if ticks < 0:
                raise ValueError(f"automation lane '{lane}' ticks must be >= 0")
            if not math.isfinite(val):
                raise ValueError(f"automation lane '{lane}' values must be finite")
            if lane in _AUTOMATION_UNIT_LANES and not 0.0 <= val <= 1.0:
                raise ValueError(f"automation lane '{lane}' values must be within [0, 1]")
            if lane == "pitch_cents":
                if not -600.0 <= val <= 600.0:
                    raise ValueError("pitch_cents values must be within ±600 cents")
                abs_pitch = pt_dict.get("absolute_pitch")
                if abs_pitch is not None:
                    if isinstance(abs_pitch, bool):
                        raise ValueError("pitch_cents absolute_pitch must be finite")
                    try:
                        abs_f = float(abs_pitch)
                    except (TypeError, ValueError) as exc:
                        raise ValueError("pitch_cents absolute_pitch must be finite") from exc
                    if not math.isfinite(abs_f) or not 0.0 <= abs_f <= 127.0:
                        raise ValueError("pitch_cents absolute_pitch values must be valid MIDI pitches in [0, 127]")
            cleaned_points.append(pt_dict)
        cleaned_points.sort(key=lambda p: (int(p["ticks"]), str(p.get("id") or "")))
        merged[lane] = cleaned_points
    return VocalAutomation.model_validate(merged)
_SUPPORTED_LANGUAGES = {
    "zh", "zh-cn", "mandarin", "cmn",
    "en", "en-us", "en-gb", "english",
    "ja", "jp", "japanese",
    "yue", "cantonese", "zh-hk",
    "mixed", "multilingual", "zh-en", "en-zh",
    "mixed-yue", "yue-en", "en-yue", "cantonese-english",
}


def _validated_send_list(value: Any) -> list[SendRoute]:
    if not isinstance(value, list):
        raise ValueError("sends must be a list of send route objects")
    sends = []
    for item in value:
        try:
            sends.append(item if isinstance(item, SendRoute) else SendRoute.model_validate(item))
        except Exception as exc:
            raise ValueError(f"invalid send route: {exc}") from exc
    return sends


def update_track(project: Project, track_id: str, patch: dict[str, Any]) -> Track:
    """Update validated track metadata/mixer fields without weakening musical validation."""
    unknown = sorted(set(patch) - _TRACK_PATCH_FIELDS)
    if unknown:
        raise ValueError("unsupported track patch fields: " + ", ".join(unknown))
    track = project.track(track_id)
    original = track.model_copy(deep=True)
    try:
        for key, value in patch.items():
            if key == "name":
                value = str(value).strip()
                if not value:
                    raise ValueError("track name must not be empty")
            elif key == "color":
                value = str(value)
                if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                    raise ValueError("track color must be a #RRGGBB hex color")
            elif key == "language":
                value = str(value).lower()
                if value not in _SUPPORTED_LANGUAGES:
                    raise ValueError(f"unsupported lyric language: {value}")
            elif key == "volume":
                if value is None or isinstance(value, bool):
                    raise ValueError("track volume must be finite linear gain in [0, 2]")
                value = float(value)
                if not math.isfinite(value) or not 0.0 <= value <= 2.0:
                    raise ValueError("track volume must be finite linear gain in [0, 2]")
            elif key == "pan":
                if value is None or isinstance(value, bool):
                    raise ValueError("track pan must be normalized in [-1, 1]")
                value = float(value)
                if not math.isfinite(value) or not -1.0 <= value <= 1.0:
                    raise ValueError("track pan must be normalized in [-1, 1]")
            elif key in {"mute", "solo", "midi_monitor_enabled"}:
                if not isinstance(value, bool):
                    raise ValueError(f"{key} must be a boolean")
            elif key == "midi_input_mode":
                value = str(value).lower()
                if value not in {"monophonic", "polyphonic"}:
                    raise ValueError("midi_input_mode must be monophonic or polyphonic")
            elif key in {"midi_channel", "midi_program", "midi_input_channel"} and value is not None:
                value = int(value)
                limit = 127 if key == "midi_program" else 15
                if not 0 <= value <= limit:
                    raise ValueError(f"{key} must be within [0, {limit}] or null")
            elif key in {"room_x", "room_distance"}:
                if value is None or isinstance(value, bool):
                    raise ValueError(f"{key} must be a finite number")
                value = float(value)
                lower, upper = (-1.0, 1.0) if key == "room_x" else (0.0, 1.0)
                if not math.isfinite(value) or not lower <= value <= upper:
                    raise ValueError(f"{key} must be within [{lower}, {upper}]")
            elif key in {"midi_input_device_id", "midi_input_device_name"}:
                if value is not None:
                    value = str(value).strip()[:200] or None
            elif key == "instrument_name":
                value = validate_instrument_name(value)
                if track.type != TrackType.AI_INSTRUMENT:
                    raise ValueError("instrument_name applies only to AI instrument tracks")
                from bdf_studio.core.instruments import AI_INSTRUMENTS
                track.midi_program = int(AI_INSTRUMENTS[value]["program"])
            elif key == "instrument_backend":
                value = str(value).strip().lower()
                if value != "midi-ddsp":
                    raise ValueError("instrument_backend currently supports only midi-ddsp")
                if track.type != TrackType.AI_INSTRUMENT:
                    raise ValueError("instrument_backend applies only to AI instrument tracks")
            elif key == "voice_id":
                value = str(value).strip()
            elif key == "reference_voice_path" and value is not None:
                value = str(value).strip() or None
            elif key == "output_target":
                value = str(value).strip()
                if not value:
                    raise ValueError("track output target must not be empty")
            elif key == "sends":
                value = _validated_send_list(value)
            elif key == "vocal_control_mode":
                value = str(value).strip().lower()
                if value not in {"auto", "score", "melody"}:
                    raise ValueError("vocal_control_mode must be auto, score, or melody")
            elif key == "vocal_pitch_shift":
                if isinstance(value, bool) or not isinstance(value, int):
                    try:
                        if isinstance(value, bool):
                            raise ValueError("vocal_pitch_shift must be an integer between -12 and 12")
                        value = int(value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError("vocal_pitch_shift must be an integer between -12 and 12") from exc
                if not -12 <= value <= 12:
                    raise ValueError("vocal_pitch_shift must be between -12 and 12")
            elif key == "vocal_auto_shift":
                if not isinstance(value, bool):
                    raise ValueError("vocal_auto_shift must be a boolean")
            elif key == "vocal_engine":
                value = str(value).strip().lower()
                if value not in {"auto", "soulx", "diffsinger"}:
                    raise ValueError("vocal_engine must be auto, soulx, or diffsinger")
            elif key in {"diffsinger_voicebank_id", "diffsinger_vocoder_id", "diffsinger_language"}:
                value = str(value or "").strip()
            elif key == "diffsinger_speaker_mix":
                if not isinstance(value, dict):
                    raise ValueError("diffsinger_speaker_mix must be a mapping of speaker names to weights")
                cleaned_mix: dict[str, float] = {}
                for spk_name, weight in value.items():
                    w = float(weight)
                    if not math.isfinite(w) or w < 0.0:
                        raise ValueError("diffsinger_speaker_mix weights must be finite and non-negative")
                    if str(spk_name).strip():
                        cleaned_mix[str(spk_name).strip()] = w
                value = cleaned_mix
            elif key == "diffsinger_steps":
                if isinstance(value, bool):
                    raise ValueError("diffsinger_steps must be an integer between 1 and 200")
                value = int(value)
                if not 1 <= value <= 200:
                    raise ValueError("diffsinger_steps must be between 1 and 200")
            elif key == "diffsinger_quality":
                from bdf_studio.engines.diffsinger import resolve_diffsinger_quality_steps

                if "diffsinger_steps" not in patch or patch.get("diffsinger_steps") is None:
                    track.diffsinger_steps = resolve_diffsinger_quality_steps(quality=str(value))
                else:
                    resolve_diffsinger_quality_steps(quality=str(value))
                continue
            elif key == "diffsinger_depth":
                value = float(value)
                if not math.isfinite(value) or not 0.0 <= value <= 1.0:
                    raise ValueError("diffsinger_depth must be between 0.0 and 1.0")
            elif key == "automation":
                validated = _validated_automation_patch(track.automation, value)
                if track.type == TrackType.VOCAL and isinstance(value, dict):
                    raw_lanes = set(value.keys())
                    track.automation.volume = list(validated.volume)
                    track.automation.pan = list(validated.pan)
                    for lane in CLIP_VOCAL_CONTROL_LANES:
                        if lane in raw_lanes:
                            pts = [pt.model_dump(mode="python") for pt in getattr(validated, lane)]
                            set_automation_lane(project, track.id, lane, pts)
                    continue
                value = validated
            setattr(track, key, value)
        validate_project(project)
    except Exception:
        project.tracks = [original if item.id == track_id else item for item in project.tracks]
        raise
    return track


_BUS_PATCH_FIELDS = {"name", "color", "mute", "volume", "pan", "output_target", "sends"}
_BUS_COLORS = ["#3aa98f", "#4f83e3", "#c7863d", "#b75fd6", "#d65767", "#79a93d"]


def create_bus(project: Project, name: str | None = None, color: str | None = None) -> BusTrack:
    """Create a mixer-only bus after validating the resulting routing graph."""
    ordinal = len(project.buses) + 1
    bus = BusTrack(
        name=(name or f"Bus {ordinal}").strip() or f"Bus {ordinal}",
        color=color or _BUS_COLORS[(ordinal - 1) % len(_BUS_COLORS)],
    )
    project.add_bus(bus)
    try:
        validate_project(project)
    except Exception:
        project.buses = [item for item in project.buses if item.id != bus.id]
        raise
    return bus


def update_bus(project: Project, bus_id: str, patch: dict[str, Any]) -> BusTrack:
    """Update validated mixer/routing fields on one bus atomically."""
    unknown = sorted(set(patch) - _BUS_PATCH_FIELDS)
    if unknown:
        raise ValueError("unsupported bus patch fields: " + ", ".join(unknown))
    bus = project.bus(bus_id)
    original = bus.model_copy(deep=True)
    try:
        for key, value in patch.items():
            if key == "name":
                value = str(value).strip()
                if not value:
                    raise ValueError("bus name must not be empty")
                if len(value) > 96:
                    raise ValueError("bus name must be at most 96 characters")
            elif key == "color":
                value = str(value).strip().lower()
                if not re.fullmatch(r"#[0-9a-f]{6}", value):
                    raise ValueError("bus color must be a #RRGGBB hex color")
            elif key == "mute":
                if not isinstance(value, bool):
                    raise ValueError("bus mute must be a boolean")
            elif key == "volume":
                if value is None or isinstance(value, bool):
                    raise ValueError("bus volume must be finite and within [0, 2]")
                value = float(value)
                if not math.isfinite(value) or not 0.0 <= value <= 2.0:
                    raise ValueError("bus volume must be finite and within [0, 2]")
            elif key == "pan":
                if value is None or isinstance(value, bool):
                    raise ValueError("bus pan must be finite and within [-1, 1]")
                value = float(value)
                if not math.isfinite(value) or not -1.0 <= value <= 1.0:
                    raise ValueError("bus pan must be finite and within [-1, 1]")
            elif key == "output_target":
                value = str(value).strip()
                if not value:
                    raise ValueError("bus output target must not be empty")
            elif key == "sends":
                value = _validated_send_list(value)
            setattr(bus, key, value)
        validate_project(project)
    except Exception:
        project.buses = [original if item.id == bus_id else item for item in project.buses]
        raise
    return bus


def delete_bus(project: Project, bus_id: str) -> bool:
    """Delete a bus and clean all references in one undoable project mutation."""
    original_tracks = [track.model_copy(deep=True) for track in project.tracks]
    original_buses = [bus.model_copy(deep=True) for bus in project.buses]
    try:
        bus = project.bus(bus_id)
        project.buses = [item for item in project.buses if item.id != bus_id]
        cleanup_bus_references(project, bus.id)
        validate_project(project)
    except Exception:
        project.tracks = original_tracks
        project.buses = original_buses
        raise
    return True


def _effect_owner(project: Project, owner_id: str):
    try:
        return project.track(owner_id)
    except KeyError:
        return project.bus(owner_id)


def _effect_chain(project: Project, track_id: str | None) -> list[EffectInstance]:
    if track_id is None:
        return project.master_effects
    return _effect_owner(project, track_id).effects


def _replace_effect_chain(project: Project, track_id: str | None, chain: list[EffectInstance]) -> None:
    if track_id is None:
        project.master_effects = chain
    else:
        _effect_owner(project, track_id).effects = chain


def add_effect(project: Project, kind: str, track_id: str | None = None) -> EffectInstance:
    """Append a validated built-in insert to a source track, mixer bus, or the master chain."""
    if kind not in {"eq3", "vocal_compressor", "studio_reverb", "vocal_deesser", "vocal_eq", "master_limiter"}:
        raise ValueError("unsupported built-in effect type: " + str(kind))
    chain = list(_effect_chain(project, track_id))
    effect = EffectInstance(type=kind)
    chain.append(effect)
    _replace_effect_chain(project, track_id, chain)
    return effect


def add_external_plugin_effect(project: Project, descriptor: dict[str, Any], track_id: str | None = None) -> EffectInstance:
    """Append a scanned native effect plug-in to a source track, mixer bus, or master chain."""
    from bdf_studio.engines.plugins import settings_from_descriptor

    if str(descriptor.get("kind") or "") != "effect":
        raise ValueError("instrument plugins cannot be mounted in audio insert chains; instrument MIDI routing is outside M5.1")
    settings = settings_from_descriptor(descriptor)
    chain = list(_effect_chain(project, track_id))
    effect = EffectInstance(type="external_plugin", external_plugin=settings)
    chain.append(effect)
    _replace_effect_chain(project, track_id, chain)
    return effect


def update_effect(project: Project, effect_id: str, patch: dict[str, Any], track_id: str | None = None) -> EffectInstance:
    """Update insert state/bypass/active/order atomically on a source track, bus, or master chain."""
    canonical_aliases = {
        "vocal_compressor": "compressor",
        "studio_reverb": "reverb",
        "vocal_deesser": "deesser",
        "master_limiter": "limiter",
    }
    allowed = {
        "active",
        "bypassed",
        "eq3",
        "low",
        "mid",
        "high",
        "compressor",
        "vocal_compressor",
        "reverb",
        "studio_reverb",
        "deesser",
        "vocal_deesser",
        "vocal_eq",
        "limiter",
        "master_limiter",
        "plugin_parameters",
        "reorder_index",
    }
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise ValueError("unsupported effect patch fields: " + ", ".join(unknown))
    normalized_patch: dict[str, Any] = dict(patch)
    for canonical_key, alias_key in canonical_aliases.items():
        if canonical_key in normalized_patch:
            if alias_key in normalized_patch:
                raise ValueError(f"cannot pass both '{canonical_key}' and '{alias_key}' in the same effect patch")
            normalized_patch[alias_key] = normalized_patch.pop(canonical_key)
    if "eq3" in normalized_patch:
        eq3_patch = normalized_patch.pop("eq3")
        if not isinstance(eq3_patch, dict):
            raise ValueError("eq3 patch must be an object")
        unknown_eq3 = sorted(set(eq3_patch) - {"low", "mid", "high"})
        if unknown_eq3:
            raise ValueError("unsupported eq3 fields: " + ", ".join(unknown_eq3))
        for band, band_val in eq3_patch.items():
            if band in normalized_patch:
                raise ValueError(f"cannot pass both 'eq3.{band}' and '{band}' in the same effect patch")
            normalized_patch[band] = band_val
    patch = normalized_patch
    chain = list(_effect_chain(project, track_id))
    index = next((i for i, item in enumerate(chain) if item.id == effect_id), None)
    if index is None:
        raise KeyError(f"effect not found: {effect_id}")
    data = chain[index].model_dump(mode="json")
    for band in ("low", "mid", "high"):
        if band in patch:
            if not isinstance(patch[band], dict):
                raise ValueError(f"{band} band patch must be an object")
            unknown_band = sorted(set(patch[band]) - {"frequency_hz", "gain_db", "q"})
            if unknown_band:
                raise ValueError(f"unsupported {band} band fields: " + ", ".join(unknown_band))
            if data.get("type") != "eq3" or not isinstance(data.get("eq3"), dict):
                raise ValueError(f"{band} band patch requires an eq3 effect")
            data["eq3"][band].update(patch[band])
    if "compressor" in patch:
        if not isinstance(patch["compressor"], dict):
            raise ValueError("compressor patch must be an object")
        allowed_compressor = {"threshold_db", "ratio", "attack_ms", "release_ms", "makeup_db"}
        unknown_compressor = sorted(set(patch["compressor"]) - allowed_compressor)
        if unknown_compressor:
            raise ValueError("unsupported compressor fields: " + ", ".join(unknown_compressor))
        if data.get("type") != "vocal_compressor" or not isinstance(data.get("vocal_compressor"), dict):
            raise ValueError("compressor patch requires a vocal_compressor effect")
        data["vocal_compressor"].update(patch["compressor"])
    if "reverb" in patch:
        if not isinstance(patch["reverb"], dict):
            raise ValueError("reverb patch must be an object")
        allowed_reverb = {"preset", "wet_percent"}
        unknown_reverb = sorted(set(patch["reverb"]) - allowed_reverb)
        if unknown_reverb:
            raise ValueError("unsupported reverb fields: " + ", ".join(unknown_reverb))
        if data.get("type") != "studio_reverb" or not isinstance(data.get("studio_reverb"), dict):
            raise ValueError("reverb patch requires a studio_reverb effect")
        data["studio_reverb"].update(patch["reverb"])
    if "deesser" in patch:
        if not isinstance(patch["deesser"], dict):
            raise ValueError("deesser patch must be an object")
        allowed_deesser = {"threshold_db", "frequency_hz", "listen"}
        unknown_deesser = sorted(set(patch["deesser"]) - allowed_deesser)
        if unknown_deesser:
            raise ValueError("unsupported deesser fields: " + ", ".join(unknown_deesser))
        if data.get("type") != "vocal_deesser" or not isinstance(data.get("vocal_deesser"), dict):
            raise ValueError("deesser patch requires a vocal_deesser effect")
        data["vocal_deesser"].update(patch["deesser"])
    if "vocal_eq" in patch:
        if not isinstance(patch["vocal_eq"], dict):
            raise ValueError("vocal_eq patch must be an object")
        allowed_vocal_eq = {"preset"}
        unknown_vocal_eq = sorted(set(patch["vocal_eq"]) - allowed_vocal_eq)
        if unknown_vocal_eq:
            raise ValueError("unsupported vocal_eq fields: " + ", ".join(unknown_vocal_eq))
        if data.get("type") != "vocal_eq" or not isinstance(data.get("vocal_eq"), dict):
            raise ValueError("vocal_eq patch requires a vocal_eq effect")
        data["vocal_eq"].update(patch["vocal_eq"])
    if "limiter" in patch:
        if not isinstance(patch["limiter"], dict):
            raise ValueError("limiter patch must be an object")
        allowed_limiter = {"gain_db", "ceiling_db", "attack_ms", "release_ms"}
        unknown_limiter = sorted(set(patch["limiter"]) - allowed_limiter)
        if unknown_limiter:
            raise ValueError("unsupported limiter fields: " + ", ".join(unknown_limiter))
        if data.get("type") != "master_limiter" or not isinstance(data.get("master_limiter"), dict):
            raise ValueError("limiter patch requires a master_limiter effect")
        data["master_limiter"].update(patch["limiter"])
    if "plugin_parameters" in patch:
        if data.get("type") != "external_plugin" or not isinstance(data.get("external_plugin"), dict):
            raise ValueError("plugin parameter patch requires an external_plugin effect")
        from bdf_studio.core.models import ExternalPluginSettings
        from bdf_studio.engines.plugins import validate_parameter_updates

        settings = ExternalPluginSettings.model_validate(data["external_plugin"])
        updates = validate_parameter_updates(settings, patch["plugin_parameters"])
        data["external_plugin"].setdefault("parameters", {}).update(updates)
    if "active" in patch:
        data["active"] = bool(patch["active"])
    if "bypassed" in patch:
        data["bypassed"] = bool(patch["bypassed"])
    updated = EffectInstance.model_validate(data)
    chain[index] = updated
    if "reorder_index" in patch:
        target = int(patch["reorder_index"])
        if not 0 <= target < len(chain):
            raise ValueError("reorder_index must be within the insert chain")
        chain.pop(index)
        chain.insert(target, updated)
    _replace_effect_chain(project, track_id, chain)
    return updated


def locate_effect(project: Project, effect_id: str) -> tuple[str, str | None, EffectInstance]:
    """Locate an insert across master, source-track, and mixer-bus chains."""
    for effect in project.master_effects:
        if effect.id == effect_id:
            return "master", None, effect
    for track in project.tracks:
        for effect in track.effects:
            if effect.id == effect_id:
                return "track", track.id, effect
    for bus in project.buses:
        for effect in bus.effects:
            if effect.id == effect_id:
                return "bus", bus.id, effect
    raise KeyError(f"effect not found: {effect_id}")


def delete_effect(project: Project, effect_id: str, track_id: str | None = None) -> None:
    chain = list(_effect_chain(project, track_id))
    remaining = [item for item in chain if item.id != effect_id]
    if len(remaining) == len(chain):
        raise KeyError(f"effect not found: {effect_id}")
    _replace_effect_chain(project, track_id, remaining)


def duplicate_track(project: Project, track_id: str, name: str | None = None) -> Track:
    """Duplicate a track with fresh object ids while sharing only immutable source media paths."""
    source = project.track(track_id)
    original_tracks = list(project.tracks)
    duplicate = source.model_copy(deep=True)
    duplicate.id = new_id("track")
    duplicate.name = (name or f"{source.name} copy").strip() or f"{source.name} copy"
    duplicate.created_by_job_id = None
    duplicate.render_path = None
    duplicate.render_revision = 0
    duplicate.render_fingerprint = None
    strip_frozen_cache_clip(duplicate)
    duplicate.frozen = None
    clip_id_map: dict[str, str] = {}
    for vocal_clip in duplicate.vocal_clips or []:
        old_clip_id = vocal_clip.id
        new_clip_id = new_id("vocalclip")
        clip_id_map[old_clip_id] = new_clip_id
        vocal_clip.id = new_clip_id
        vocal_clip.render_path = None
        vocal_clip.render_revision = 0
        vocal_clip.render_fingerprint = None
        vocal_clip.render_preroll_seconds = 0.0
    for note in duplicate.notes:
        note.id = new_id("note")
        if note.clip_id and note.clip_id in clip_id_map:
            note.clip_id = clip_id_map[note.clip_id]
    for breath in duplicate.breaths:
        breath.id = new_id("br")
    for clip in duplicate.clips:
        clip.id = new_id("clip")
        clip.created_by_job_id = None
        clip.updated_by_job_id = None
    for midi_clip in duplicate.midi_clips or []:
        midi_clip.id = new_id("midiclip")
        for midi_note in midi_clip.notes:
            midi_note.id = new_id("mnote")
        for curve_points in (midi_clip.controller_curves or {}).values():
            for point in curve_points:
                point.id = new_id("midicc")
    for effect in duplicate.effects:
        effect.id = new_id("fx")
    for voice in duplicate.unison_voices:
        voice.id = new_id("uv")
    for layer in duplicate.instrument_unison_layers:
        layer.id = new_id("il")
    index = project.tracks.index(source)
    project.tracks.insert(index + 1, duplicate)
    try:
        validate_project(project)
    except Exception:
        project.tracks = original_tracks
        raise
    return duplicate


def create_vocal_doubles(
    project: Project,
    track_id: str,
    count: int = 2,
    similarity: float = 87.5,
    randomize_user_pitch: bool = False,
    seed: int | None = None,
) -> list[Track]:
    """Create editable humanized vocal-double tracks.

    ACE documents the panel inputs and the kinds of humanization, but not its
    proprietary object count/panning or random distribution. This is therefore a
    deterministic bounded BDF Studio interpretation: new vocal tracks contain editable
    note copies, never fake rendered audio.
    """
    source = project.track(track_id)
    if source.type != TrackType.VOCAL:
        raise ValueError("vocal doubles require a vocal track")
    if not source.notes:
        raise ValueError("vocal doubles require a track with notes")
    if not 1 <= count <= 4:
        raise ValueError("vocal double count must be between 1 and 4")
    if not 50.0 <= similarity <= 100.0:
        raise ValueError("similarity must be between 50 and 100 percent")
    dissimilarity = (100.0 - similarity) / 100.0
    if seed is None:
        payload = json.dumps([note.model_dump(mode="json") for note in source.sorted_notes()], sort_keys=True)
        seed = int(hashlib.sha256(payload.encode()).hexdigest()[:12], 16)
    created: list[Track] = []
    source_index = project.tracks.index(source)
    pan_pattern = [-0.5, 0.5, -0.75, 0.75]

    for double_index in range(count):
        rng = random.Random(seed * 16 + double_index)
        double = Track(
            name=f"{source.name} double {double_index + 1}",
            type=TrackType.VOCAL,
            color=source.color,
            voice_id=source.voice_id,
            reference_voice_path=source.reference_voice_path,
            openutau_singer=source.openutau_singer,
            openutau_phonemizer=source.openutau_phonemizer,
            language=source.language,
            volume=source.volume,
            pan=pan_pattern[double_index % len(pan_pattern)],
            mute=source.mute,
            solo=source.solo,
            midi_channel=source.midi_channel,
            midi_program=source.midi_program,
            room_x=source.room_x,
            room_distance=source.room_distance,
        )
        double.automation = source.automation.model_copy(deep=True)
        clip_id_map: dict[str, str] = {}
        double.vocal_clips = []
        for original_clip in source.vocal_clips or []:
            copied_clip = original_clip.model_copy(deep=True)
            new_clip_id = new_id("vocalclip")
            clip_id_map[original_clip.id] = new_clip_id
            copied_clip.id = new_clip_id
            copied_clip.render_path = None
            copied_clip.render_revision = 0
            copied_clip.render_fingerprint = None
            copied_clip.render_preroll_seconds = 0.0
            if randomize_user_pitch:
                for point in copied_clip.automation.pitch_cents:
                    point.value = max(-600.0, min(600.0, point.value + rng.uniform(-35.0, 35.0) * dissimilarity))
            double.vocal_clips.append(copied_clip)
        double.breaths = [breath.model_copy(deep=True) for breath in source.breaths]
        for breath in double.breaths:
            breath.id = new_id("br")
        double.effects = [effect.model_copy(deep=True) for effect in source.effects]
        for effect in double.effects:
            effect.id = new_id("fx")
        if randomize_user_pitch:
            for point in double.automation.pitch_cents:
                point.value = max(-600.0, min(600.0, point.value + rng.uniform(-35.0, 35.0) * dissimilarity))

        copied: list[Note] = []
        for original in source.sorted_notes():
            note = original.model_copy(deep=True)
            note.id = new_id("note")
            if note.clip_id and note.clip_id in clip_id_map:
                note.clip_id = clip_id_map[note.clip_id]
            if not note.phonemes and note.lyric.strip() and note.lyric.strip() != "-":
                ensure_note_phonemes(note, effective_note_language(note, source), project.tick_duration_seconds(original.start_ticks, original.duration_ticks) * 1000.0)
            max_shift = round(original.duration_ticks * 0.20 * dissimilarity)
            note.start_ticks = max(0, original.start_ticks + (rng.randint(-max_shift, max_shift) if max_shift else 0))
            duration_factor = 1.0 + rng.uniform(-0.5, 0.5) * dissimilarity
            note.duration_ticks = max(1, round(original.duration_ticks * duration_factor))
            if randomize_user_pitch:
                for point in note.pitch_curve:
                    point.cents = max(-600.0, min(600.0, point.cents + rng.uniform(-35.0, 35.0) * dissimilarity))
            if note.phonemes:
                ordered = list(note.phonemes)
                first_vowel_index = next((index for index, phoneme in enumerate(ordered) if phoneme.is_vowel), None)
                if first_vowel_index is not None:
                    original_duration_ms = project.tick_duration_seconds(original.start_ticks, original.duration_ticks) * 1000.0
                    original_body_total = sum(phoneme.duration_ms for phoneme in ordered[first_vowel_index:])
                    original_body_is_generated = abs(original_body_total - original_duration_ms) <= max(2.0, original_duration_ms * 0.03)
                    pre = ordered[:first_vowel_index]
                    scale = 1.0 + rng.uniform(-0.45, 0.45) * dissimilarity
                    pre_durations = [max(1.0, phoneme.duration_ms * scale * (rng.uniform(0.92, 1.08) if dissimilarity else 1.0)) for phoneme in pre]
                    total_pre = sum(pre_durations)
                    if pre and total_pre:
                        clamped = min(95.0, max(35.0, total_pre))
                        pre_durations = [duration * clamped / total_pre for duration in pre_durations]
                        cursor = 0.0
                        for index in range(len(pre) - 1, -1, -1):
                            cursor -= pre_durations[index]
                            pre[index].start_ms = cursor
                            pre[index].duration_ms = pre_durations[index]
                    body = ordered[first_vowel_index:]
                    original_vowel_total = sum(phoneme.duration_ms for phoneme in body if phoneme.is_vowel)
                    cursor = 0.0
                    for phoneme in body:
                        duration = phoneme.duration_ms
                        if not phoneme.is_vowel:
                            duration = max(1.0, duration * (1.0 + rng.uniform(-0.55, 0.55) * dissimilarity))
                        phoneme.start_ms = cursor
                        phoneme.duration_ms = duration
                        cursor += duration
                    if dissimilarity and original_body_is_generated and original_vowel_total > 0.0:
                        new_duration_ms = project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0
                        consonant_total = sum(phoneme.duration_ms for phoneme in body if not phoneme.is_vowel)
                        target_vowel_total = max(float(len([phoneme for phoneme in body if phoneme.is_vowel])), new_duration_ms - consonant_total)
                        vowel_scale = target_vowel_total / original_vowel_total
                        for phoneme in body:
                            if phoneme.is_vowel:
                                phoneme.duration_ms = max(1.0, phoneme.duration_ms * vowel_scale)
                        cursor = 0.0
                        for phoneme in body:
                            phoneme.start_ms = cursor
                            cursor += phoneme.duration_ms
                    note.phonemes = ordered
            copied.append(note)

        if double.vocal_clips:
            double.vocal_clips.sort(key=lambda clip: (clip.start_ticks, clip.id))
            clip_order = {clip.id: idx for idx, clip in enumerate(double.vocal_clips)}
            clip_orig_start = {clip.id: int(clip.start_ticks) for clip in double.vocal_clips}
            copied.sort(
                key=lambda note: (
                    clip_orig_start.get(note.clip_id or "", note.start_ticks),
                    clip_order.get(note.clip_id or "", -1),
                    note.start_ticks,
                    note.pitch,
                    note.id,
                )
            )
        else:
            copied.sort(key=lambda note: (note.start_ticks, note.pitch, note.id))
        previous_end = 0
        for note in copied:
            if note.start_ticks < previous_end:
                note.start_ticks = previous_end
            previous_end = note.start_ticks + note.duration_ticks
        double.notes = copied
        if double.vocal_clips:
            members_by_clip: dict[str, list[Note]] = {}
            for note in copied:
                if note.clip_id:
                    members_by_clip.setdefault(note.clip_id, []).append(note)
            for clip in double.vocal_clips:
                members = members_by_clip.get(clip.id)
                if not members:
                    continue
                clip_start = min(int(clip.start_ticks), min(int(n.start_ticks) for n in members))
                clip_end = max(int(clip.start_ticks) + int(clip.duration_ticks), max(int(n.start_ticks) + int(n.duration_ticks) for n in members))
                clip.start_ticks = clip_start
                clip.duration_ticks = max(1, clip_end - clip_start)
            kept_clips = []
            for idx, clip in enumerate(double.vocal_clips):
                if members_by_clip.get(clip.id):
                    kept_clips.append(clip)
                    continue
                prev_end = (int(kept_clips[-1].start_ticks) + int(kept_clips[-1].duration_ticks)) if kept_clips else 0
                next_start = next(
                    (
                        int(later.start_ticks)
                        for later in double.vocal_clips[idx + 1:]
                        if members_by_clip.get(later.id)
                    ),
                    None,
                )
                if next_start is not None and prev_end >= next_start:
                    continue
                kept_clips.append(clip)
            double.vocal_clips = kept_clips
            for prev_clip, next_clip in zip(double.vocal_clips, double.vocal_clips[1:], strict=False):
                prev_end = int(prev_clip.start_ticks) + int(prev_clip.duration_ticks)
                if prev_end > int(next_clip.start_ticks):
                    prev_members = members_by_clip.get(prev_clip.id) or []
                    next_members = members_by_clip.get(next_clip.id) or []
                    min_boundary = max((int(n.start_ticks) + int(n.duration_ticks) for n in prev_members), default=int(prev_clip.start_ticks) + 1)
                    max_boundary = min((int(n.start_ticks) for n in next_members), default=prev_end)
                    boundary = max(min_boundary, min(int(next_clip.start_ticks), max_boundary))
                    prev_clip.duration_ticks = max(1, boundary - int(prev_clip.start_ticks))
                    next_end = max(boundary + 1, int(next_clip.start_ticks) + int(next_clip.duration_ticks))
                    next_clip.start_ticks = boundary
                    next_clip.duration_ticks = max(1, next_end - boundary)
        created.append(double)

    for offset, double in enumerate(created, start=1):
        project.tracks.insert(source_index + offset, double)
    validate_project(project)
    return created


def delete_track(project: Project, track_id: str) -> bool:
    """Delete a track object; media/render files are user assets and are not removed."""
    target = project.track(track_id)
    if target.frozen is not None:
        raise FrozenTrackLockError(f'track "{target.name}" is frozen; unfreeze it before deleting')
    original_tracks = list(project.tracks)
    project.tracks = [track for track in project.tracks if track.id != track_id]
    try:
        validate_project(project)
    except Exception:
        project.tracks = original_tracks
        raise
    project.touch()
    return True


def transpose_track_pitch_automation(track: Track, semitones: int) -> None:
    """Shift explicit absolute-pitch automation anchors alongside track transposition."""
    shift = float(semitones)
    if shift == 0.0:
        return
    for automation in [track.automation, *[clip.automation for clip in (track.vocal_clips or [])]]:
        for point in automation.pitch_cents:
            if point.absolute_pitch is not None:
                point.absolute_pitch = max(0.0, min(127.0, float(point.absolute_pitch) + shift))


def crop_audio_clip_temporal_metadata(
    project: Project,
    clip: AudioClip,
    old_start_ticks: int,
    old_duration_ticks: int,
    slice_start_ticks: int,
    slice_duration_ticks: int,
    *,
    fresh_ids: bool = False,
) -> None:
    """Trim and re-origin clip-local warp markers, beats, downbeats, and lyrics after cropping/splitting."""
    if slice_start_ticks == old_start_ticks and slice_duration_ticks == old_duration_ticks:
        return
    crop_offset_sec = max(0.0, project.seconds_between_ticks(old_start_ticks, slice_start_ticks))
    crop_dur_sec = max(0.0, project.tick_duration_seconds(slice_start_ticks, slice_duration_ticks))
    crop_end_sec = crop_offset_sec + crop_dur_sec
    delta_ticks = slice_start_ticks - old_start_ticks

    if clip.beat_times:
        clip.beat_times = [
            round(max(0.0, float(t) - crop_offset_sec), 6)
            for t in clip.beat_times
            if crop_offset_sec - 1e-6 <= float(t) <= crop_end_sec + 1e-6
        ]
    if clip.downbeat_times:
        clip.downbeat_times = [
            round(max(0.0, float(t) - crop_offset_sec), 6)
            for t in clip.downbeat_times
            if crop_offset_sec - 1e-6 <= float(t) <= crop_end_sec + 1e-6
        ]
    if clip.transcribed_lyrics:
        trimmed_lyrics = []
        for ly in clip.transcribed_lyrics:
            if float(ly.end) <= crop_offset_sec + 1e-6 or float(ly.start) >= crop_end_sec - 1e-6:
                continue
            new_s = round(max(0.0, float(ly.start) - crop_offset_sec), 6)
            new_e = round(min(crop_dur_sec, float(ly.end) - crop_offset_sec), 6)
            if new_e > new_s + 1e-6:
                trimmed_lyrics.append(ly.model_copy(update={"start": new_s, "end": new_e}))
        clip.transcribed_lyrics = trimmed_lyrics
    if clip.warp_markers:
        trimmed_markers = []
        for marker in clip.warp_markers:
            new_src = round(float(marker.source_seconds) - crop_offset_sec, 6)
            new_tgt = round(float(marker.target_seconds) - crop_offset_sec, 6)
            if new_tgt < -1e-6 or new_tgt > crop_dur_sec + 1e-6:
                continue
            new_src = 0.0 if abs(new_src) < 1e-6 else new_src
            new_tgt = 0.0 if abs(new_tgt) < 1e-6 else new_tgt
            updates: dict[str, Any] = {
                "source_seconds": new_src,
                "target_seconds": new_tgt,
            }
            if marker.target_ticks is not None:
                updates["target_ticks"] = round(float(marker.target_ticks) - float(delta_ticks), 6)
            if fresh_ids:
                updates["id"] = new_id("warp")
            trimmed_markers.append(marker.model_copy(update=updates))
        clip.warp_markers = trimmed_markers


def reorder_track(project: Project, track_id: str, index: int) -> Track:
    """Move a track to an exact zero-based arrangement index."""
    track = project.track(track_id)
    if index < 0 or index >= len(project.tracks):
        raise ValueError(f"track index must be within [0, {len(project.tracks) - 1}]")
    project.tracks.remove(track)
    project.tracks.insert(index, track)
    return track


def validate_note_create_fields(payload: dict[str, Any]) -> None:
    """Reject silent note-creation typos and caller-forged identity before mutation."""
    if not isinstance(payload, dict):
        raise ValueError("note creation payload must be an object")
    if "id" in payload:
        raise ValueError("server-minted note id cannot be supplied during note creation")
    unknown = sorted(set(payload) - set(Note.model_fields))
    if unknown:
        raise ValueError("unknown note fields in note creation: " + ", ".join(unknown))


def add_notes(project: Project, track_id: str, note_payloads: list[dict[str, Any]]) -> list[Note]:
    track = project.track(track_id)
    if track.type != TrackType.VOCAL:
        raise ValueError(f'notes can only be added to vocal tracks (got "{track.type.value}")')
    if track.frozen is not None:
        raise FrozenTrackLockError(f'track "{track.name}" is frozen; unfreeze it before adding notes')
    for payload in note_payloads:
        validate_note_create_fields(payload)
    validated_notes = [Note.model_validate(payload) for payload in note_payloads]
    prior_notes = list(track.notes)
    added = []
    try:
        for note_obj in validated_notes:
            added.append(track.add_note(note_obj))
        validate_project(project)
    except Exception:
        track.notes = prior_notes
        raise
    return added


_NOTE_STRUCTURAL_FIELDS = {"id", "clip_id"}


def validate_note_patch_fields(patch: dict[str, Any]) -> None:
    """Reject silent note-patch typos and structural membership rewrites before mutation."""
    if not isinstance(patch, dict):
        raise ValueError("note patch must be an object")
    keys = set(patch)
    structural = sorted(keys & _NOTE_STRUCTURAL_FIELDS)
    if structural:
        raise ValueError("structural note fields cannot be changed through update-note: " + ", ".join(structural))
    unknown = sorted(keys - set(Note.model_fields))
    if unknown:
        raise ValueError("unknown note fields in update-note: " + ", ".join(unknown))


def update_note(project: Project, track_id: str, note_id: str, patch: dict[str, Any]) -> Note:
    validate_note_patch_fields(patch)
    track = project.track(track_id)
    note = track.note(note_id)
    data = note.model_dump()
    data.update(patch)
    if ("lyric" in patch or "language" in patch) and "phonemes" not in patch:
        # Saved automatic phonemes are derived state. Keeping them after a lyric/language
        # edit makes the renderer mistake the stale derivation for a manual override.
        # Explicit pronunciation edits in the same patch remain authoritative.
        data["phonemes"] = []
    updated = Note.model_validate(data)
    if (
        "duration_ticks" in patch
        and "phonemes" not in patch
        and note.duration_ticks != updated.duration_ticks
        and updated.phonemes
    ):
        if any(bool(ph.locked) for ph in updated.phonemes):
            old_ms = max(20.0, project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0)
            new_ms = max(20.0, project.tick_duration_seconds(updated.start_ticks, updated.duration_ticks) * 1000.0)
            scale = new_ms / old_ms
            rescaled: list[Phoneme] = []
            prev_orig_e: float | None = None
            prev_new_e: float | None = None
            for ph in sorted(updated.phonemes, key=lambda item: item.start_ms):
                orig_s = float(ph.start_ms)
                orig_e = orig_s + max(5.0, float(ph.duration_ms))
                mapped_s = orig_s if orig_s <= 0.0 else orig_s * scale
                mapped_e = orig_e if orig_e <= 0.0 else orig_e * scale
                if prev_new_e is not None:
                    start = prev_new_e if (prev_orig_e is not None and abs(orig_s - prev_orig_e) <= 0.75) else max(mapped_s, prev_new_e)
                else:
                    start = mapped_s
                start_r = round(start, 2)
                end_r = round(max(start_r + 5.0, mapped_e), 2)
                dur_r = round(max(5.0, end_r - start_r), 2)
                rescaled.append(
                    ph.model_copy(
                        update={
                            "start_ms": start_r,
                            "duration_ms": dur_r,
                        }
                    )
                )
                prev_orig_e = orig_e
                prev_new_e = round(start_r + dur_r, 2)
            updated.phonemes = rescaled
        else:
            updated.phonemes = []
    # Preserve vocal clip containment/non-overlap invariants on note updates (X-DATA-02).
    if track.type == TrackType.VOCAL and track.vocal_clips and updated.clip_id:
        owner = next((clip for clip in track.vocal_clips if clip.id == updated.clip_id), None)
        if owner is not None and (updated.start_ticks < owner.start_ticks or updated.end_ticks > owner.end_ticks):
            expanded_start = min(owner.start_ticks, updated.start_ticks)
            expanded_end = max(owner.end_ticks, updated.end_ticks)
            for other in track.vocal_clips:
                if other.id == owner.id:
                    continue
                if expanded_start < other.end_ticks and expanded_end > other.start_ticks:
                    raise ValueError("note extends outside its vocal clip into an adjacent vocal clip")
    prior_notes = list(track.notes)
    track.notes = [updated if item.id == note_id else item for item in track.notes]
    track.notes.sort(key=lambda item: (item.start_ticks, item.pitch))
    try:
        validate_project(project)
    except Exception:
        track.notes = prior_notes
        raise
    return updated


def _pitch_cents_at(points: list[PitchPoint], offset_ms: float) -> float:
    if not points:
        return 0.0
    ordered = sorted(points, key=lambda point: point.offset_ms)
    if offset_ms <= ordered[0].offset_ms:
        return float(ordered[0].cents)
    if offset_ms >= ordered[-1].offset_ms:
        return float(ordered[-1].cents)
    for left, right in zip(ordered, ordered[1:], strict=False):
        if left.offset_ms <= offset_ms <= right.offset_ms:
            ratio = (offset_ms - left.offset_ms) / max(1e-9, right.offset_ms - left.offset_ms)
            return float(left.cents + (right.cents - left.cents) * ratio)
    return float(ordered[-1].cents)


def _split_pitch_curve(points: list[PitchPoint], split_ms: float) -> tuple[list[PitchPoint], list[PitchPoint]]:
    if not points:
        return [], []
    boundary = _pitch_cents_at(points, split_ms)
    first = [point.model_copy(deep=True) for point in sorted(points, key=lambda item: item.offset_ms) if point.offset_ms < split_ms]
    first.append(PitchPoint(offset_ms=split_ms, cents=boundary))
    second = [PitchPoint(offset_ms=0.0, cents=boundary)]
    for point in sorted(points, key=lambda item: item.offset_ms):
        if point.offset_ms > split_ms:
            second.append(PitchPoint(offset_ms=point.offset_ms - split_ms, cents=point.cents))
    return first, second


def _split_phonemes_at_vowel(phonemes: list[Phoneme], split_ms: float) -> tuple[list[Phoneme], list[Phoneme]]:
    if not phonemes:
        return [], []
    ordered = [item.model_copy(deep=True) for item in sorted(phonemes, key=lambda point: point.start_ms)]
    split_index = None
    for index, phoneme in enumerate(ordered):
        end_ms = phoneme.start_ms + phoneme.duration_ms
        if phoneme.is_vowel and phoneme.start_ms <= split_ms < end_ms:
            split_index = index
            break
    if split_index is None:
        raise ValueError("split point must fall inside a sustained vowel; consonant-only tails cannot become independent sung notes")

    first: list[Phoneme] = []
    for index, phoneme in enumerate(ordered):
        end_ms = phoneme.start_ms + phoneme.duration_ms
        if end_ms <= split_ms:
            first.append(phoneme.model_copy(deep=True))
        elif index == split_index:
            part = phoneme.model_copy(deep=True)
            part.duration_ms = split_ms - phoneme.start_ms
            if part.duration_ms > 0.75:
                first.append(part)
        if index >= split_index:
            break

    source = ordered[split_index]
    vowel_end = source.start_ms + source.duration_ms
    second = [
        Phoneme(
            symbol=source.symbol,
            start_ms=0.0,
            duration_ms=vowel_end - split_ms,
            is_vowel=True,
            locked=bool(source.locked),
        )
    ]
    cursor = second[0].duration_ms
    for phoneme in ordered[split_index + 1:]:
        continuation = phoneme.model_copy(deep=True)
        continuation.start_ms = cursor
        second.append(continuation)
        cursor += continuation.duration_ms
    return first, second


def split_note_object(project: Project, track: Track, note: Note, split_ticks: int) -> tuple[Note, Note]:
    """Split one note object while preserving vowel continuity and expressive timing truthfully.

    This pure helper does not mutate the containing track; callers own replacement,
    validation, and persistence. It is shared by piano-roll splitting and arrangement
    vocal-range slicing so phonemes, pitch curves, vibrato, and continuation lyrics
    follow exactly the same rules.
    """
    if isinstance(split_ticks, bool) or (isinstance(split_ticks, float) and not split_ticks.is_integer()):
        raise ValueError("split_ticks must be an integer")
    split_ticks = int(split_ticks)
    if split_ticks <= note.start_ticks or split_ticks >= note.start_ticks + note.duration_ticks:
        raise ValueError("split position must be inside the selected note")
    left_ticks = split_ticks - note.start_ticks
    right_ticks = note.start_ticks + note.duration_ticks - split_ticks
    original_duration_ms = project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0
    flexible = track_allows_flexible_phoneme_timing(track)
    working_note = note.model_copy(deep=True)
    if working_note.lyric.strip() == "-" and not working_note.phonemes:
        notes_copy = [item.model_copy(deep=True) for item in track.notes]
        if not any(item.id == working_note.id for item in notes_copy):
            notes_copy.append(working_note.model_copy(deep=True))
        ensure_ordered_note_phonemes(
            notes_copy,
            lambda item: effective_note_language(item, track),
            lambda item: project.tick_duration_seconds(item.start_ticks, item.duration_ticks) * 1000.0,
            require_beat_anchor=not flexible,
        )
        resolved = next((item for item in notes_copy if item.id == working_note.id), None)
        if resolved is not None:
            working_note.phonemes = resolved.phonemes
    elif working_note.lyric.strip() or working_note.phonemes:
        ensure_note_phonemes(
            working_note,
            effective_note_language(working_note, track),
            original_duration_ms,
            require_beat_anchor=not flexible,
        )
    split_ms = project.tick_duration_seconds(note.start_ticks, left_ticks) * 1000.0
    first_phonemes, second_phonemes = _split_phonemes_at_vowel(working_note.phonemes, split_ms) if working_note.phonemes else ([], [])
    first_pitch, second_pitch = _split_pitch_curve(working_note.pitch_curve, split_ms)

    first = working_note.model_copy(deep=True)
    first.duration_ticks = left_ticks
    first.phonemes = first_phonemes
    first.pitch_curve = first_pitch

    second = working_note.model_copy(deep=True)
    second.id = new_id("note")
    second.start_ticks = split_ticks
    second.duration_ticks = right_ticks
    second.phonemes = second_phonemes
    second.pitch_curve = second_pitch
    if second_phonemes:
        second.lyric = "-"
    if (second_phonemes or not note.lyric.strip()) and "continuation" not in second.techniques:
        # Empty-lyric notes have no vowel continuation token to write, but the right-hand
        # piece is still a structural continuation of the original expressive span.
        second.techniques.append("continuation")

    if note.vibrato:
        vibrato = note.vibrato
        total_ms = original_duration_ms
        start_ms = vibrato.start_ratio * total_ms
        span_ms = max(0.0, total_ms - start_ms)
        attack_ms = max(0.0, min(1.0, vibrato.attack_ratio)) * span_ms
        release_ms = max(0.0, min(1.0, vibrato.release_ratio)) * span_ms
        attack_end_ms = start_ms + attack_ms
        release_start_ms = total_ms - release_ms if release_ms > 0 else float("inf")
        continuation_phase = vibrato.phase + math.tau * vibrato.frequency_hz * (split_ms / 1000.0)
        tolerance_ms = 0.05
        second_duration_ms = max(1e-9, total_ms - split_ms)
        if split_ms <= start_ms + tolerance_ms:
            # Split before activation: the first piece has no vibrato and the second
            # piece preserves the same absolute activation/envelope shape exactly.
            first.vibrato = None
            second.vibrato = vibrato.model_copy(deep=True)
            second.vibrato.start_ratio = max(0.0, min(1.0, (start_ms - split_ms) / second_duration_ms))
            second.vibrato.phase = continuation_phase
        elif split_ms + tolerance_ms >= attack_end_ms and split_ms <= release_start_ms + tolerance_ms:
            # Split inside the full-strength plateau. Attack can be represented exactly
            # in the first piece because its slope/start are unchanged; release can be
            # represented exactly in the second because both share the same absolute end.
            first.vibrato = vibrato.model_copy(deep=True)
            first.vibrato.start_ratio = max(0.0, min(1.0, start_ms / max(1e-9, split_ms)))
            first_span_ms = max(1e-9, split_ms - start_ms)
            first_attack_ratio = attack_ms / first_span_ms
            if first_attack_ratio > 1.000001:
                raise ValueError("split point inside vibrato attack cannot be represented truthfully")
            first.vibrato.attack_ratio = max(0.0, min(1.0, first_attack_ratio))
            first.vibrato.release_ratio = 0.0
            second.vibrato = Vibrato(
                start_ratio=0.0,
                depth_cents=vibrato.depth_cents,
                frequency_hz=vibrato.frequency_hz,
                phase=continuation_phase,
                attack_ratio=0.0,
                release_ratio=max(0.0, min(1.0, release_ms / second_duration_ms)),
            )
        else:
            raise ValueError("split point falls inside the vibrato attack/release transition where the current envelope model cannot represent a nonzero carry-in truthfully; split before activation or inside the full-strength plateau")
    else:
        first.vibrato = None
        second.vibrato = None

    return first, second


def split_note(project: Project, track_id: str, note_id: str, split_ticks: int) -> tuple[Note, Note]:
    """Split a note in a track while preserving vowel continuity and expressive timing truthfully."""
    track = project.track(track_id)
    note = track.note(note_id)
    first, second = split_note_object(project, track, note, split_ticks)
    prior_notes = list(track.notes)
    track.notes = [item for item in track.notes if item.id != note.id] + [first, second]
    track.notes.sort(key=lambda item: (item.start_ticks, item.pitch))
    try:
        validate_project(project)
    except Exception:
        track.notes = prior_notes
        raise
    return first, second


def _reconstruct_continuation_vibrato(project: Project, notes: list[Note], total_ms: float) -> Vibrato | None:
    """Reconstruct one vibrato span from exactly representable split continuations.

    The model has no nonzero carry-in envelope parameter, so arbitrary envelope-bearing
    vibrato pieces cannot be merged truthfully. This accepts the plateau/pre-activation
    piece shapes produced by `split_note` and rejects transition-carry-in shapes loudly.
    """
    tolerance_ms = 1.0
    infos = []
    silent_ranges = []
    for note in notes:
        offset_ms = project.seconds_between_ticks(notes[0].start_ticks, note.start_ticks) * 1000.0
        duration_ms = project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0
        if note.vibrato:
            infos.append({"note": note, "vibrato": note.vibrato, "offset": offset_ms, "duration": duration_ms})
        else:
            silent_ranges.append((offset_ms, offset_ms + duration_ms, note.id))
    if not infos:
        return None

    template = infos[0]["vibrato"]
    frequency = template.frequency_hz
    for info in infos:
        vibrato = info["vibrato"]
        if abs(vibrato.depth_cents - template.depth_cents) > 0.01 or abs(vibrato.frequency_hz - frequency) > 0.001:
            raise ValueError("split continuations have inconsistent vibrato depth/frequency and cannot be merged truthfully")

    activation_start_ms = None
    merged_phase = None
    for info in infos:
        vibrato = info["vibrato"]
        local_start_ms = vibrato.start_ratio * info["duration"] if vibrato.start_ratio > 0.000001 else 0.0
        candidate_start = info["offset"] + local_start_ms
        if activation_start_ms is None:
            activation_start_ms = candidate_start
        elif vibrato.start_ratio > 0.000001 and abs(candidate_start - activation_start_ms) > tolerance_ms:
            raise ValueError("split continuations have inconsistent vibrato start times and cannot be merged truthfully")
        candidate_phase = (vibrato.phase - math.tau * frequency * info["offset"] / 1000.0) % math.tau
        if merged_phase is None:
            merged_phase = candidate_phase
        else:
            phase_error = abs((candidate_phase - merged_phase + math.pi) % math.tau - math.pi)
            if phase_error > 0.05:
                raise ValueError("split continuations have inconsistent vibrato phase and cannot be merged truthfully")

    assert activation_start_ms is not None and merged_phase is not None
    for _start, end, _note_id in silent_ranges:
        if end > activation_start_ms + tolerance_ms:
            raise ValueError("vibrato continuity is broken inside the selected continuation chain")

    first_info = infos[0]
    final_info = infos[-1]
    first_vibrato = first_info["vibrato"]
    final_vibrato = final_info["vibrato"]
    first_local_start = first_vibrato.start_ratio * first_info["duration"] if first_vibrato.start_ratio > 0.000001 else 0.0
    first_local_span = max(0.0, first_info["duration"] - first_local_start)
    attack_ms = max(0.0, min(1.0, first_vibrato.attack_ratio)) * first_local_span
    attack_end_ms = activation_start_ms + attack_ms
    first_piece_end = first_info["offset"] + first_info["duration"]

    if len(infos) > 1:
        if first_vibrato.release_ratio > 0.000001:
            raise ValueError("vibrato release begins before an intermediate split boundary and cannot be merged truthfully")
        for info in infos[1:-1]:
            vibrato = info["vibrato"]
            if vibrato.start_ratio > 0.000001 or vibrato.attack_ratio > 0.000001 or vibrato.release_ratio > 0.000001:
                raise ValueError("intermediate vibrato continuation pieces must be full-strength plateau segments to merge truthfully")
        if final_vibrato.start_ratio > 0.000001 or final_vibrato.attack_ratio > 0.000001:
            raise ValueError("final vibrato continuation piece has an attack/carry-in shape that cannot be merged truthfully")
        final_local_span = final_info["duration"]
    else:
        final_local_span = first_local_span

    release_ms = max(0.0, min(1.0, final_vibrato.release_ratio)) * final_local_span
    release_start_ms = total_ms - release_ms if release_ms > 0 else float("inf")
    if len(infos) > 1 and release_ms > 0 and release_start_ms < final_info["offset"] - tolerance_ms:
        raise ValueError("vibrato release starts before the final continuation piece and cannot be merged truthfully")
    if len(infos) > 1 and attack_end_ms > first_piece_end + tolerance_ms:
        raise ValueError("vibrato attack continues beyond the first continuation piece and cannot be merged truthfully")

    vibrato_span_ms = total_ms - activation_start_ms
    if vibrato_span_ms <= 0:
        raise ValueError("vibrato activation starts after the merged note end")
    return Vibrato(
        start_ratio=max(0.0, min(1.0, activation_start_ms / total_ms)),
        depth_cents=template.depth_cents,
        frequency_hz=frequency,
        phase=merged_phase,
        attack_ratio=max(0.0, min(1.0, attack_ms / vibrato_span_ms)),
        release_ratio=max(0.0, min(1.0, release_ms / vibrato_span_ms)),
    )



def insert_melismatic_note(project: Project, track_id: str, note_id: str, start_ticks: int, duration_ticks: int, pitch: int) -> tuple[Note, list[Note]]:
    """Insert a pitched vowel continuation inside a host note without breaking monophony.

    The host is split at both boundaries with the same vowel/phoneme, pitch-curve,
    and vibrato-continuation rules as manual splitting. The interior piece keeps
    those continuation phonemes/expressive splits but receives the new pitch and
    explicit ``-`` lyric. Bounds outside the host are rejected rather than
    silently overlapping a monophonic vocal line.
    """
    track = project.track(track_id)
    host = track.note(note_id)
    start_ticks = int(start_ticks)
    duration_ticks = int(duration_ticks)
    end_ticks = start_ticks + duration_ticks
    host_end = host.start_ticks + host.duration_ticks
    if pitch < 0 or pitch > 127:
        raise ValueError("melismatic pitch must be a valid MIDI note")
    if duration_ticks <= 0:
        raise ValueError("melismatic note duration must be positive")
    if not host.start_ticks < start_ticks or not end_ticks < host_end:
        raise ValueError("melismatic drawing must lie strictly inside the host note")
    original_notes = [item.model_copy(deep=True) for item in track.notes]
    try:
        _, continuation = split_note(project, track_id, note_id, start_ticks)
        middle, _ = split_note(project, track_id, continuation.id, end_ticks)
        middle.pitch = int(pitch)
        middle.lyric = "-"
        validate_project(project)
    except Exception:
        track.notes = original_notes
        raise
    return middle, sorted(track.notes, key=lambda item: (item.start_ticks, item.pitch))


def merge_notes(project: Project, track_id: str, note_ids: list[str]) -> Note:
    """Merge contiguous vocal notes without inventing pitch, phoneme, or expression data.

    Pitch differences are preserved as exact cent offsets relative to the first note's
    written pitch. Velocity/vibrato configurations that cannot be represented by one
    note are rejected loudly rather than approximated away.
    """
    if len(note_ids) < 2:
        raise ValueError("select at least two contiguous notes to merge")
    if len(set(note_ids)) != len(note_ids):
        raise ValueError("duplicate notes cannot be merged")
    track = project.track(track_id)
    by_id = {note.id: note for note in track.notes}
    missing = [note_id for note_id in note_ids if note_id not in by_id]
    if missing:
        raise KeyError(f"note not found: {missing[0]}")
    notes = sorted((by_id[note_id] for note_id in note_ids), key=lambda note: note.start_ticks)
    for left, right in zip(notes, notes[1:], strict=False):
        if left.end_ticks != right.start_ticks:
            raise ValueError("only exactly contiguous selected notes can be merged; include intervening notes or close gaps first")
    distinct_clip_ids = {note.clip_id for note in notes}
    if len(distinct_clip_ids) > 1:
        raise ValueError("notes from different vocal clips cannot be merged")
    if len({note.velocity for note in notes}) != 1:
        raise ValueError("notes with different velocities cannot be merged truthfully into one velocity yet")
    if len({note.pitch_snap_first for note in notes}) != 1:
        raise ValueError("notes with different pitch-snap behavior cannot be merged truthfully")
    if len({round(note.pitch_modulation, 4) for note in notes}) != 1:
        raise ValueError("notes with different pitch modulation cannot be merged truthfully")
    if len({effective_note_language(note, track) for note in notes if note.lyric.strip() and note.lyric.strip() != "-"}) > 1:
        raise ValueError("notes with different per-note languages cannot be merged truthfully")
    continuation_chain = all((note.lyric == "-" or not note.lyric.strip()) and "continuation" in note.techniques for note in notes[1:])
    if any(note.vibrato for note in notes) and not continuation_chain:
        raise ValueError("vibrato-bearing notes can only be merged when they are split continuations of one vibrato span")
    if not continuation_chain:
        for note in notes:
            if note.phonemes and note.lyric.strip() and note.lyric.strip() != "-":
                default_symbols = [token.symbol for token in phonemes_for_text(note.lyric, effective_note_language(note, track))]
                if [phoneme.symbol for phoneme in note.phonemes] != default_symbols:
                    raise ValueError("notes with custom phoneme overrides cannot be merged yet; reset phonemes first rather than losing pronunciation edits")

    first = notes[0]
    merged_duration = notes[-1].end_ticks - first.start_ticks
    merged = first.model_copy(deep=True)
    merged.duration_ticks = merged_duration
    merged.lyric = (
        first.lyric
        if (continuation_chain and first.lyric.strip() == "-")
        else "".join(note.lyric for note in notes if note.lyric != "-")
    )
    if continuation_chain and "continuation" in first.techniques:
        merged.techniques = sorted({technique for note in notes for technique in note.techniques})
    else:
        merged.techniques = sorted({technique for note in notes for technique in note.techniques if technique != "continuation"})

    prior_notes = [n.model_copy(deep=True) for n in track.notes]
    try:
        if any(note.lyric.strip() == "-" and not note.phonemes for note in notes):
            ensure_ordered_note_phonemes(
                track.notes,
                lambda item: effective_note_language(item, track),
                lambda item: project.tick_duration_seconds(item.start_ticks, item.duration_ticks) * 1000.0,
                require_beat_anchor=not track_allows_flexible_phoneme_timing(track),
            )
        merged_phonemes: list[Phoneme] = []
        merged_pitch: list[PitchPoint] = []
        base_pitch = first.pitch
        flexible = track_allows_flexible_phoneme_timing(track)
        for index, note in enumerate(notes):
            note_duration_ms = project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0
            if note.lyric.strip() != "-" and (note.lyric.strip() or note.phonemes):
                ensure_note_phonemes(
                    note,
                    effective_note_language(note, track),
                    note_duration_ms,
                    require_beat_anchor=not flexible,
                )
            note_offset_ms = project.seconds_between_ticks(first.start_ticks, note.start_ticks) * 1000.0
            if continuation_chain:
                for phoneme in sorted(note.phonemes, key=lambda item: item.start_ms):
                    shifted = phoneme.model_copy(deep=True)
                    shifted.start_ms += note_offset_ms
                    merged_phonemes.append(shifted)

            ordered_pitch = sorted(note.pitch_curve, key=lambda item: item.offset_ms)
            pitch_delta = (note.pitch - base_pitch) * 100.0
            start_cents = pitch_delta + _pitch_cents_at(ordered_pitch, 0.0)
            end_cents = pitch_delta + _pitch_cents_at(ordered_pitch, note_duration_ms)
            if index > 0 and merged_pitch:
                before = _pitch_cents_at(merged_pitch, max(0.0, note_offset_ms - 0.01))
                merged_pitch.append(PitchPoint(offset_ms=max(0.0, note_offset_ms - 0.01), cents=before))
            merged_pitch.append(PitchPoint(offset_ms=note_offset_ms, cents=start_cents))
            for point in ordered_pitch:
                absolute = note_offset_ms + point.offset_ms
                if absolute <= note_offset_ms + 0.005 or absolute >= note_offset_ms + note_duration_ms - 0.005:
                    continue
                merged_pitch.append(PitchPoint(offset_ms=absolute, cents=point.cents + pitch_delta))
            end_offset = note_offset_ms + note_duration_ms
            if index == len(notes) - 1:
                merged_pitch.append(PitchPoint(offset_ms=end_offset, cents=end_cents))
            else:
                merged_pitch.append(PitchPoint(offset_ms=max(0.0, end_offset - 0.01), cents=end_cents))

        if continuation_chain and merged_phonemes:
            coalesced: list[Phoneme] = []
            for phoneme in sorted(merged_phonemes, key=lambda item: item.start_ms):
                if coalesced:
                    previous = coalesced[-1]
                    if previous.symbol == phoneme.symbol and previous.is_vowel and phoneme.is_vowel and abs(previous.start_ms + previous.duration_ms - phoneme.start_ms) <= 0.75:
                        previous.duration_ms += phoneme.duration_ms
                        continue
                coalesced.append(phoneme)
            merged_phonemes = coalesced

        # Deduplicate near-identical anchors while preserving deliberate pitch steps.
        deduped: list[PitchPoint] = []
        for point in sorted(merged_pitch, key=lambda item: item.offset_ms):
            if deduped and abs(point.offset_ms - deduped[-1].offset_ms) < 0.02 and abs(point.cents - deduped[-1].cents) < 0.01:
                continue
            deduped.append(point)
        merged.pitch_curve = deduped
        merged.phonemes = merged_phonemes if continuation_chain else []
        merged.vibrato = None
        if continuation_chain:
            total_ms = project.tick_duration_seconds(first.start_ticks, merged_duration) * 1000.0
            merged.vibrato = _reconstruct_continuation_vibrato(project, notes, total_ms)

        ids = {note.id for note in notes}
        track.notes = [note for note in track.notes if note.id not in ids] + [merged]
        track.notes.sort(key=lambda item: (item.start_ticks, item.pitch))
        validate_project(project)
    except Exception:
        track.notes = prior_notes
        raise
    return merged


def delete_note(project: Project, track_id: str, note_id: str) -> bool:
    track = project.track(track_id)
    prior_notes = list(track.notes)
    deleted = track.delete_note(note_id)
    if deleted:
        try:
            validate_project(project)
        except Exception:
            track.notes = prior_notes
            raise
    return deleted


def set_automation_lane(project: Project, track_id: str, lane: str, points: list[dict[str, Any]]) -> list[EnvelopePoint]:
    if lane not in AUTOMATION_KEYS:
        raise ValueError(f"unsupported automation lane: {lane}")
    track = project.track(track_id)
    for point in points:
        validate_payload_object_fields(point, EnvelopePoint, "automation point")
    parsed = sorted((EnvelopePoint.model_validate(point) for point in points), key=lambda point: point.ticks)
    if lane == "pitch_cents":
        if any(point.value < -600 or point.value > 600 for point in parsed):
            raise ValueError("pitch_cents values must be within ±600 cents")
        if any(point.absolute_pitch is not None and not 0.0 <= point.absolute_pitch <= 127.0 for point in parsed):
            raise ValueError("pitch_cents absolute_pitch values must be valid MIDI pitches in [0, 127]")
    elif lane == "pan":
        if any(not math.isfinite(point.value) or point.value < -1 or point.value > 1 for point in parsed):
            raise ValueError("pan values must be finite and normalized in [-1, 1]")
    elif lane == "volume":
        if any(not math.isfinite(point.value) or point.value < 0 or point.value > 2 for point in parsed):
            raise ValueError("volume values must be finite linear gain in [0, 2]")
    elif any(not math.isfinite(point.value) or point.value < 0 or point.value > 1 for point in parsed):
        raise ValueError(f"{lane} values must be normalized in [0, 1]")
    if track.type == TrackType.VOCAL and lane in CLIP_VOCAL_CONTROL_LANES:
        # This atom replaces the whole effective lane across active clips without
        # mutating disabled clips. Redistribute points by active clip containment
        # so a later replacement cannot leave stale active clip points behind.
        active_clips = [clip for clip in (track.vocal_clips or []) if not clip.disabled]
        all_clip_starts = {int(clip.start_ticks) for clip in (track.vocal_clips or [])}
        setattr(track.automation, lane, [])
        for clip in active_clips:
            setattr(clip.automation, lane, [])
        for point in parsed:
            pt_tick = int(point.ticks)
            containing = []
            for clip in active_clips:
                c_start = int(clip.start_ticks)
                c_end = c_start + int(clip.duration_ticks)
                if c_start <= pt_tick < c_end or (pt_tick == c_end and c_end not in all_clip_starts):
                    containing.append(clip)
            target = containing[-1].automation if containing else track.automation
            getattr(target, lane).append(point.model_copy(deep=True))
        for owner in [track.automation, *[clip.automation for clip in active_clips]]:
            setattr(owner, lane, sorted(getattr(owner, lane), key=lambda point: point.ticks))
    else:
        setattr(track.automation, lane, parsed)
    return parsed


def upsert_breath(project: Project, track_id: str, payload: dict[str, Any], breath_id: str | None = None) -> Breath:
    validate_payload_object_fields(payload, Breath, "breath", forbidden={"id"})
    track = project.track(track_id)
    if breath_id:
        for index, breath in enumerate(track.breaths):
            if breath.id == breath_id:
                data = breath.model_dump()
                data.update(payload)
                updated = Breath.model_validate(data)
                track.breaths[index] = updated
                track.breaths.sort(key=lambda item: item.start_ticks)
                return updated
        raise KeyError(f"breath not found: {breath_id}")
    breath = Breath.model_validate(payload)
    track.breaths.append(breath)
    track.breaths.sort(key=lambda item: item.start_ticks)
    return breath


def delete_breath(project: Project, track_id: str, breath_id: str) -> bool:
    track = project.track(track_id)
    before = len(track.breaths)
    track.breaths = [breath for breath in track.breaths if breath.id != breath_id]
    return len(track.breaths) != before


def normalize_clip_color(value: Any) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    color = str(value).strip().lower()
    if not re.fullmatch(r"#[0-9a-f]{6}", color):
        raise ValueError("clip color must be a #RRGGBB hex color or empty to follow the track color")
    return color


def set_clip_color(project: Project, clip_id: str, color: Any) -> tuple[str, AudioClip | MidiClip]:
    """Set or clear an individual audio/MIDI clip color override.

    `None`/empty means the clip follows its current track color, matching the
    documented ACE default. The exact ACE picker/palette internals are undocumented;
    BDF Studio stores a plain local #RRGGBB override without claiming proprietary UI parity.
    """
    normalized = normalize_clip_color(color)
    for track in project.tracks:
        for clip in track.clips:
            if clip.id == clip_id:
                clip.color = normalized
                project.touch()
                return "audio", clip
        for clip in track.midi_clips or []:
            if clip.id == clip_id:
                clip.color = normalized
                project.touch()
                return "midi", clip
    raise KeyError(f"clip not found: {clip_id}")


def upsert_audio_clip(project: Project, track_id: str, payload: dict[str, Any], clip_id: str | None = None) -> AudioClip:
    validate_payload_object_fields(payload, AudioClip, "audio clip", forbidden={"id"})
    track = project.track(track_id)
    path = payload.get("path")
    if path is not None and not Path(str(path)).exists():
        raise ValueError(f"audio clip file does not exist: {path}")
    if clip_id:
        for index, clip in enumerate(track.clips):
            if clip.id == clip_id:
                data = clip.model_dump()
                data.update(payload)
                updated = AudioClip.model_validate(data)
                track.clips[index] = updated
                track.clips.sort(key=lambda item: item.start_ticks)
                return updated
        raise KeyError(f"clip not found: {clip_id}")
    clip = AudioClip.model_validate(payload)
    track.clips.append(clip)
    track.clips.sort(key=lambda item: item.start_ticks)
    return clip


def delete_audio_clip(project: Project, track_id: str, clip_id: str) -> bool:
    track = project.track(track_id)
    removed_paths = [clip.path for clip in track.clips if clip.id == clip_id]
    before = len(track.clips)
    track.clips = [clip for clip in track.clips if clip.id != clip_id]
    if len(track.clips) != before:
        clear_orphaned_media_render_path(track, removed_paths)
        return True
    return False


def _invalidate_project_vocal_renders(project: Project) -> None:
    for track in project.tracks:
        if track.type != TrackType.VOCAL:
            continue
        track.render_path = None
        track.render_revision = 0
        track.render_fingerprint = None
        for vclip in track.vocal_clips or []:
            _clear_vocal_clip_render(vclip)


def set_tempo_map(project: Project, bpm: float | None, points: list[dict[str, Any]]) -> list[TempoPoint]:
    for point in points:
        validate_payload_object_fields(point, TempoPoint, "tempo point")
    next_bpm = project.bpm
    if bpm is not None:
        if isinstance(bpm, bool) or not math.isfinite(float(bpm)) or float(bpm) < 1 or float(bpm) > 360:
            raise ValueError("bpm must be between 1 and 360")
        next_bpm = float(bpm)
    for point in points:
        raw_bpm = float(point.get("bpm", 120.0))
        if isinstance(point.get("bpm"), bool) or not math.isfinite(raw_bpm) or raw_bpm < 1 or raw_bpm > 360:
            raise ValueError("tempo point bpm must be between 1 and 360")
    parsed = [TempoPoint.model_validate(point) for point in points]
    deduped: dict[int, TempoPoint] = {}
    for point in parsed:
        if point.ticks > 0:
            if point.bpm < 1 or point.bpm > 360:
                raise ValueError("tempo point bpm must be between 1 and 360")
            deduped[point.ticks] = point
    next_map = [deduped[ticks] for ticks in sorted(deduped)]
    prev_bpm = project.bpm
    prev_map = list(project.tempo_map)
    project.bpm = next_bpm
    try:
        project.tempo_map = next_map
        project.ticks_to_seconds(project.duration_ticks())
    except Exception:
        project.bpm = prev_bpm
        project.tempo_map = prev_map
        raise
    if prev_bpm != project.bpm or prev_map != project.tempo_map:
        _invalidate_project_vocal_renders(project)
    return project.tempo_map


def set_signature_map(project: Project, time_signature: dict[str, Any] | None, points: list[dict[str, Any]]) -> list[TimeSignaturePoint]:
    """Validated measure-addressed section signature editing shared by CLI/MCP."""
    next_sig = project.time_signature
    if time_signature is not None:
        validate_payload_object_fields(time_signature, TimeSignature, "time signature")
        next_sig = TimeSignature.model_validate(time_signature)
    parsed: list[TimeSignaturePoint] = []
    for raw in points:
        validate_payload_object_fields(raw, TimeSignaturePoint, "signature point")
        raw_bar = raw.get("bar", 0)
        if isinstance(raw_bar, bool) or int(raw_bar) <= 0:
            raise ValueError("positive signature markers must use bar numbers greater than zero; edit the initial signature separately")
        point = TimeSignaturePoint.model_validate(raw)
        parsed.append(point)
    deduped: dict[int, TimeSignaturePoint] = {}
    for point in parsed:
        deduped[int(point.bar)] = point
    next_map = [deduped[bar] for bar in sorted(deduped)]
    prev_sig = project.time_signature
    prev_map = list(project.signature_map)
    try:
        project.time_signature = next_sig
        project.signature_map = next_map
        # Force measure/tick conversion evaluation so malformed maps cannot be saved silently.
        project.ticks_for_bar(max([point.bar for point in project.signature_map], default=0) + 1)
    except Exception:
        project.time_signature = prev_sig
        project.signature_map = prev_map
        raise
    if prev_sig != project.time_signature or prev_map != project.signature_map:
        _invalidate_project_vocal_renders(project)
    return project.signature_map


def assign_voice(project: Project, track_id: str, voice_id: str, reference_voice_path: str | None) -> dict[str, Any]:
    track = project.track(track_id)
    if reference_voice_path and not Path(reference_voice_path).exists():
        raise ValueError(f"reference voice file does not exist: {reference_voice_path}")
    track.voice_id = voice_id
    track.reference_voice_path = reference_voice_path
    return {"track_id": track.id, "voice_id": track.voice_id, "reference_voice_path": track.reference_voice_path}


def _clip_duration(project: Project, clip: AudioClip) -> int:
    return int(clip.duration_ticks or project.ppq * 8)


def _sample_envelope_point(points: list[EnvelopePoint], ticks: int) -> EnvelopePoint | None:
    if not points:
        return None
    ordered = sorted(points, key=lambda point: point.ticks)
    if ticks < ordered[0].ticks:
        return ordered[0].model_copy(update={"ticks": ticks})
    if ticks == ordered[0].ticks:
        return ordered[0].model_copy(deep=True)
    if ticks > ordered[-1].ticks:
        return ordered[-1].model_copy(update={"ticks": ticks})
    if ticks == ordered[-1].ticks:
        return ordered[-1].model_copy(deep=True)
    for left, right in zip(ordered, ordered[1:], strict=False):
        if left.ticks <= ticks <= right.ticks:
            if ticks == left.ticks:
                return left.model_copy(deep=True)
            if ticks == right.ticks:
                return right.model_copy(deep=True)
            if left.curve == "step":
                return left.model_copy(update={"ticks": ticks})
            ratio = (ticks - left.ticks) / max(1, right.ticks - left.ticks)
            value = float(left.value + (right.value - left.value) * ratio)
            if left.absolute_pitch is not None and right.absolute_pitch is not None:
                abs_pitch: float | None = float(left.absolute_pitch + (right.absolute_pitch - left.absolute_pitch) * ratio)
            elif left.absolute_pitch is not None:
                abs_pitch = float(left.absolute_pitch)
            else:
                abs_pitch = right.absolute_pitch
            voiced = left.voiced if left.voiced == right.voiced else (left.voiced if left.voiced is not None else right.voiced)
            return EnvelopePoint(ticks=ticks, value=value, curve=left.curve, voiced=voiced, absolute_pitch=abs_pitch)
    return ordered[-1].model_copy(update={"ticks": ticks})


def _envelope_value(points: list[EnvelopePoint], ticks: int) -> float | None:
    sampled = _sample_envelope_point(points, ticks)
    return None if sampled is None else float(sampled.value)


def _ripple_envelope_lane(
    lane: list[EnvelopePoint],
    start_ticks: int,
    end_ticks: int,
    ripple: int,
) -> tuple[list[EnvelopePoint], int]:
    if not lane:
        return [], 0
    ordered = sorted(lane, key=lambda point: point.ticks)
    has_before = any(point.ticks < start_ticks for point in ordered)
    has_inside = any(start_ticks <= point.ticks < end_ticks for point in ordered)
    has_after = any(point.ticks >= end_ticks for point in ordered)
    start_point = _sample_envelope_point(ordered, start_ticks)
    end_point = _sample_envelope_point(ordered, end_ticks)
    kept: list[EnvelopePoint] = []
    removed_count = 0
    for point in ordered:
        if point.ticks < start_ticks:
            kept.append(point)
        elif point.ticks >= end_ticks:
            point.ticks = max(0, point.ticks - ripple)
            kept.append(point)
        else:
            removed_count += 1
    if (has_before or has_inside) and has_after:
        if has_before and start_point is not None and end_point is not None and start_ticks > 0:
            differs = (
                abs(start_point.value - end_point.value) > 1e-6
                or start_point.voiced != end_point.voiced
                or start_point.absolute_pitch != end_point.absolute_pitch
            )
            if differs and not any(point.ticks == start_ticks - 1 for point in kept):
                kept.append(start_point.model_copy(update={"ticks": start_ticks - 1}))
        if end_point is not None and not any(point.ticks == start_ticks for point in kept):
            kept.append(end_point.model_copy(update={"ticks": start_ticks}))
    elif has_before and has_inside and not has_after:
        if start_point is not None and not any(point.ticks == start_ticks for point in kept):
            kept.append(start_point.model_copy(update={"ticks": start_ticks}))
    return sorted(kept, key=lambda point: point.ticks), removed_count


def _slice_midi_clip_span(
    clip: MidiClip,
    local_start: int,
    local_end: int,
    new_start_ticks: int,
    *,
    fresh_id: bool,
) -> MidiClip | None:
    """Extract a bounded slice of a MidiClip using clip-local ticks [local_start, local_end)."""
    duration = int(local_end) - int(local_start)
    if duration <= 0:
        return None
    piece = clip.model_copy(deep=True)
    if fresh_id:
        piece.id = new_id("midiclip")
    piece.start_ticks = max(0, int(new_start_ticks))
    piece.duration_ticks = duration
    piece_notes: list[MidiNote] = []
    for note in clip.notes:
        n_start = max(0, int(note.start_ticks))
        n_end = int(note.end_ticks)
        if n_end <= local_start or n_start >= local_end:
            continue
        clipped_start = max(local_start, n_start)
        clipped_end = min(local_end, n_end)
        if clipped_end > clipped_start:
            piece_notes.append(
                note.model_copy(
                    update={
                        "id": new_id("midinote") if fresh_id else note.id,
                        "start_ticks": clipped_start - local_start,
                        "duration_ticks": clipped_end - clipped_start,
                    }
                )
            )
    piece.notes = piece_notes
    raw_curves = clip.controller_curves or {}
    piece.controller_curves = slice_controller_curves(raw_curves, local_start, local_end)
    for key, raw_points in raw_curves.items():
        norm_key = normalize_controller_key(key)
        if norm_key in piece.controller_curves and raw_points and local_end < clip.duration_ticks:
            edge_val = int(round(control_value_at(raw_points, local_end, norm_key)))
            merged = [pt for pt in piece.controller_curves[norm_key] if pt.tick != duration]
            merged.append(MidiControlPoint(tick=duration, value=edge_val))
            piece.controller_curves[norm_key] = sorted(merged, key=lambda item: (item.tick, item.id))
    piece.fade_in_ticks = min(clip.fade_in_ticks if local_start == 0 else 0, duration)
    piece.fade_out_ticks = min(clip.fade_out_ticks if local_end == clip.duration_ticks else 0, duration)
    validate_midi_clip_fades(piece)
    return piece


def _ripple_vocal_automation(
    automation: VocalAutomation,
    start_ticks: int,
    end_ticks: int,
    ripple: int,
    removed: dict[str, int],
    *,
    anchor_boundary: bool = True,
) -> None:
    """Ripple-delete [start_ticks, end_ticks) across every VocalAutomation lane in place."""
    for lane_name in AUTOMATION_KEYS:
        lane = getattr(automation, lane_name)
        if anchor_boundary:
            kept, lane_removed = _ripple_envelope_lane(lane, start_ticks, end_ticks, ripple)
            removed["automation_points"] += lane_removed
            setattr(automation, lane_name, kept)
        else:
            kept = []
            for point in lane:
                if point.ticks < start_ticks:
                    kept.append(point)
                elif point.ticks >= end_ticks:
                    point.ticks = max(0, point.ticks - ripple)
                    kept.append(point)
                else:
                    removed["automation_points"] += 1
            setattr(automation, lane_name, sorted(kept, key=lambda point: point.ticks))


def _clear_vocal_clip_render(clip: VocalClip) -> None:
    clip.render_path = None
    clip.render_revision = 0
    clip.render_fingerprint = None
    clip.render_preroll_seconds = 0.0


def ripple_delete_time_range(project: Project, start_ticks: int, end_ticks: int) -> dict:
    """Destructively ripple-delete a musical time range across every track.

    Vocal notes crossing either boundary are split with the same vowel-continuity
    rules as manual note splitting; invalid boundary positions fail loudly rather
    than creating lyrically impossible notes. Audio, MIDI, and vocal clips are cut
    and shifted consistently.
    """
    start_ticks = int(start_ticks)
    end_ticks = int(end_ticks)
    if start_ticks < 0 or end_ticks <= start_ticks:
        raise ValueError("ripple delete requires 0 <= start_ticks < end_ticks")
    for track in project.tracks:
        if track.frozen is not None:
            raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before editing notes, clips, or effects")
    if project.video_track and project.video_track.clip is not None:
        vc_check = project.video_track.clip
        if vc_check.start_ticks < start_ticks and (vc_check.start_ticks + vc_check.duration_ticks) > end_ticks:
            raise ValueError(
                "cannot ripple-delete inside the middle of a video clip because the video track supports only one continuous clip; trim or clear the video clip first"
            )
    ripple = end_ticks - start_ticks
    candidate = project.model_copy(deep=True)

    # Boundary-split vocal notes atomically. split_note validates invariants and
    # refuses consonant-only continuations, so a failed attempt must not partially
    # mutate the user's project.
    before_split = candidate.model_copy(deep=True)
    try:
        for boundary in (start_ticks, end_ticks):
            for track in candidate.tracks:
                for note in list(track.notes):
                    if note.start_ticks < boundary < note.start_ticks + note.duration_ticks:
                        split_note(candidate, track.id, note.id, boundary)
    except Exception:
        candidate = before_split
        raise

    removed = {"clips": 0, "notes": 0, "breaths": 0, "automation_points": 0, "tempo_points": 0}
    for track in candidate.tracks:
        new_clips: list[AudioClip] = []
        for original in sorted(track.clips, key=lambda item: item.start_ticks):
            clip = original.model_copy(deep=True)
            duration = _clip_duration(candidate, clip)
            clip_start = clip.start_ticks
            clip_end = clip_start + duration
            if duration <= 0:
                continue
            if clip_end <= start_ticks:
                new_clips.append(clip)
            elif clip_start >= end_ticks:
                clip.start_ticks = max(0, clip.start_ticks - ripple)
                new_clips.append(clip)
            elif clip_start >= start_ticks and clip_end <= end_ticks:
                removed["clips"] += 1
            elif clip_start < start_ticks and clip_end <= end_ticks:
                clip.duration_ticks = start_ticks - clip_start
                clip.fade_out_ticks = 0
                clip.fade_in_ticks = min(clip.fade_in_ticks, max(0, clip.duration_ticks))
                if clip.duration_ticks > 0:
                    crop_audio_clip_temporal_metadata(
                        candidate,
                        clip,
                        clip_start,
                        duration,
                        clip_start,
                        clip.duration_ticks,
                    )
                    new_clips.append(clip)
                    removed["clips"] += 1
            elif clip_start >= start_ticks and clip_end > end_ticks:
                cut = end_ticks - clip_start
                clip.offset_ticks += cut
                clip.duration_ticks = clip_end - end_ticks
                clip.start_ticks = start_ticks
                clip.fade_in_ticks = 0
                clip.fade_out_ticks = min(clip.fade_out_ticks, max(0, clip.duration_ticks))
                if clip.duration_ticks > 0:
                    crop_audio_clip_temporal_metadata(
                        candidate,
                        clip,
                        clip_start,
                        duration,
                        end_ticks,
                        clip.duration_ticks,
                    )
                new_clips.append(clip)
                removed["clips"] += 1
            else:  # crosses the whole deletion range
                right = clip.model_copy(deep=True)
                right.id = new_id("clip")
                right.start_ticks = start_ticks
                right.duration_ticks = clip_end - end_ticks
                right.offset_ticks += end_ticks - clip_start
                right.fade_in_ticks = 0
                right.fade_out_ticks = min(right.fade_out_ticks, max(0, right.duration_ticks))
                clip.duration_ticks = start_ticks - clip_start
                clip.fade_out_ticks = 0
                clip.fade_in_ticks = min(clip.fade_in_ticks, max(0, clip.duration_ticks))
                if clip.duration_ticks > 0:
                    crop_audio_clip_temporal_metadata(
                        candidate,
                        clip,
                        clip_start,
                        duration,
                        clip_start,
                        clip.duration_ticks,
                    )
                    new_clips.append(clip)
                if right.duration_ticks > 0:
                    crop_audio_clip_temporal_metadata(
                        candidate,
                        right,
                        clip_start,
                        duration,
                        end_ticks,
                        right.duration_ticks,
                        fresh_ids=True,
                    )
                    new_clips.append(right)
                removed["clips"] += 1
        track.clips = sorted(new_clips, key=lambda item: item.start_ticks)

        new_midi_clips: list[MidiClip] = []
        for original in sorted(track.midi_clips or [], key=lambda item: (item.start_ticks, item.id)):
            clip_start = original.start_ticks
            clip_end = original.start_ticks + original.duration_ticks
            if clip_end <= start_ticks:
                new_midi_clips.append(original.model_copy(deep=True))
            elif clip_start >= end_ticks:
                shifted = original.model_copy(deep=True)
                shifted.start_ticks = max(0, clip_start - ripple)
                new_midi_clips.append(shifted)
            elif clip_start >= start_ticks and clip_end <= end_ticks:
                removed["clips"] += 1
            elif clip_start < start_ticks and clip_end <= end_ticks:
                left = _slice_midi_clip_span(original, 0, start_ticks - clip_start, clip_start, fresh_id=False)
                if left is not None:
                    new_midi_clips.append(left)
                removed["clips"] += 1
            elif clip_start >= start_ticks and clip_end > end_ticks:
                right = _slice_midi_clip_span(original, end_ticks - clip_start, original.duration_ticks, start_ticks, fresh_id=False)
                if right is not None:
                    new_midi_clips.append(right)
                removed["clips"] += 1
            else:
                left = _slice_midi_clip_span(original, 0, start_ticks - clip_start, clip_start, fresh_id=False)
                right = _slice_midi_clip_span(original, end_ticks - clip_start, original.duration_ticks, start_ticks, fresh_id=True)
                if left is not None:
                    new_midi_clips.append(left)
                if right is not None:
                    new_midi_clips.append(right)
                removed["clips"] += 1
        track.midi_clips = sorted(new_midi_clips, key=lambda item: (item.start_ticks, item.id))

        kept_notes = []
        for note in track.notes:
            note_end = note.start_ticks + note.duration_ticks
            if note_end <= start_ticks:
                kept_notes.append(note)
            elif note.start_ticks >= end_ticks:
                note.start_ticks = max(0, note.start_ticks - ripple)
                kept_notes.append(note)
            else:
                removed["notes"] += 1
        track.notes = sorted(kept_notes, key=lambda item: (item.start_ticks, item.pitch))

        new_vocal_clips: list[VocalClip] = []
        split_clip_id_map: dict[str, str] = {}
        for original in sorted(track.vocal_clips or [], key=lambda item: (item.start_ticks, item.id)):
            v_clip = original.model_copy(deep=True)
            v_start = v_clip.start_ticks
            v_end = v_start + v_clip.duration_ticks
            if v_end <= start_ticks:
                _ripple_vocal_automation(v_clip.automation, start_ticks, end_ticks, ripple, removed, anchor_boundary=False)
                new_vocal_clips.append(v_clip)
            elif v_start >= end_ticks:
                v_clip.start_ticks = max(0, v_start - ripple)
                _ripple_vocal_automation(v_clip.automation, start_ticks, end_ticks, ripple, removed, anchor_boundary=True)
                new_vocal_clips.append(v_clip)
            elif v_start >= start_ticks and v_end <= end_ticks:
                removed["clips"] += 1
            elif v_start < start_ticks and v_end <= end_ticks:
                v_clip.duration_ticks = start_ticks - v_start
                _clear_vocal_clip_render(v_clip)
                _ripple_vocal_automation(v_clip.automation, start_ticks, end_ticks, ripple, removed, anchor_boundary=True)
                if v_clip.duration_ticks > 0:
                    new_vocal_clips.append(v_clip)
                removed["clips"] += 1
            elif v_start >= start_ticks and v_end > end_ticks:
                v_clip.start_ticks = start_ticks
                v_clip.duration_ticks = v_end - end_ticks
                _clear_vocal_clip_render(v_clip)
                _ripple_vocal_automation(v_clip.automation, start_ticks, end_ticks, ripple, removed, anchor_boundary=True)
                if v_clip.duration_ticks > 0:
                    new_vocal_clips.append(v_clip)
                removed["clips"] += 1
            else:
                right = v_clip.model_copy(deep=True)
                right.id = new_id("vocalclip")
                split_clip_id_map[v_clip.id] = right.id
                right.start_ticks = start_ticks
                right.duration_ticks = v_end - end_ticks
                v_clip.duration_ticks = start_ticks - v_start
                _clear_vocal_clip_render(v_clip)
                _clear_vocal_clip_render(right)
                for lane_name in AUTOMATION_KEYS:
                    lane = getattr(original.automation, lane_name)
                    has_before = any(pt.ticks < start_ticks for pt in lane)
                    has_inside = any(start_ticks <= pt.ticks < end_ticks for pt in lane)
                    has_after = any(pt.ticks >= end_ticks for pt in lane)
                    left_pt = _sample_envelope_point(lane, start_ticks) if (has_before and (has_inside or has_after)) else None
                    right_pt = _sample_envelope_point(lane, end_ticks) if (has_after and (has_before or has_inside)) else None
                    left_points = [pt.model_copy(deep=True) for pt in lane if pt.ticks < start_ticks]
                    if left_pt is not None and not any(pt.ticks == start_ticks for pt in left_points):
                        left_points.append(left_pt.model_copy(update={"ticks": start_ticks}))
                    right_points = []
                    for pt in lane:
                        if pt.ticks >= end_ticks:
                            shifted_pt = pt.model_copy(deep=True)
                            shifted_pt.ticks = max(0, pt.ticks - ripple)
                            right_points.append(shifted_pt)
                        elif start_ticks <= pt.ticks < end_ticks:
                            removed["automation_points"] += 1
                    if right_pt is not None and not any(pt.ticks == start_ticks for pt in right_points):
                        right_points.append(right_pt.model_copy(update={"ticks": start_ticks}))
                    setattr(v_clip.automation, lane_name, sorted(left_points, key=lambda pt: pt.ticks))
                    setattr(right.automation, lane_name, sorted(right_points, key=lambda pt: pt.ticks))
                if v_clip.duration_ticks > 0:
                    new_vocal_clips.append(v_clip)
                if right.duration_ticks > 0:
                    new_vocal_clips.append(right)
                removed["clips"] += 1
        if split_clip_id_map:
            for note in track.notes:
                if note.clip_id in split_clip_id_map and note.start_ticks >= start_ticks:
                    note.clip_id = split_clip_id_map[note.clip_id]
        track.vocal_clips = sorted(new_vocal_clips, key=lambda item: (item.start_ticks, item.id))

        kept_breaths = []
        for breath in track.breaths:
            breath_end = breath.start_ticks + breath.duration_ticks
            if breath_end <= start_ticks:
                kept_breaths.append(breath)
            elif breath.start_ticks >= end_ticks:
                breath.start_ticks = max(0, breath.start_ticks - ripple)
                kept_breaths.append(breath)
            else:
                removed["breaths"] += 1
        track.breaths = sorted(kept_breaths, key=lambda item: item.start_ticks)

        _ripple_vocal_automation(track.automation, start_ticks, end_ticks, ripple, removed, anchor_boundary=True)

    if candidate.tempo_map:
        kept_tempo = []
        for point in candidate.tempo_map:
            if point.ticks == 0 or point.ticks < start_ticks:
                kept_tempo.append(point)
            elif point.ticks >= end_ticks:
                point.ticks = max(0, point.ticks - ripple)
                kept_tempo.append(point)
            else:
                removed["tempo_points"] += 1
        deduped = []
        seen = set()
        for point in sorted(kept_tempo, key=lambda item: item.ticks):
            if point.ticks in seen:
                continue
            seen.add(point.ticks)
            deduped.append(point)
        candidate.tempo_map = deduped

    if candidate.chord_track and candidate.chord_track.clips:
        kept_chord_clips: list[ChordClip] = []
        for original in candidate.chord_track.clips:
            loops = max(0, int(original.loop_count or 0)) + 1
            total_dur = original.duration_ticks * loops
            c_start = original.start_ticks
            c_end = c_start + total_dur
            if c_end <= start_ticks:
                kept_chord_clips.append(original)
            elif c_start >= end_ticks:
                shifted = original.model_copy(deep=True)
                shifted.start_ticks = max(0, c_start - ripple)
                kept_chord_clips.append(shifted)
            elif c_start >= start_ticks and c_end <= end_ticks:
                removed["clips"] += 1
            else:
                cycle_dur = original.duration_ticks
                intact_before: list[int] = []
                touched_indices: list[int] = []
                intact_after: list[int] = []
                for loop_idx in range(loops):
                    iter_start = c_start + loop_idx * cycle_dur
                    iter_end = iter_start + cycle_dur
                    if iter_end <= start_ticks:
                        intact_before.append(loop_idx)
                    elif iter_start >= end_ticks:
                        intact_after.append(loop_idx)
                    else:
                        touched_indices.append(loop_idx)

                # Extract surviving chord fragments only from cycles that actually overlapped [start_ticks, end_ticks).
                seen_chord_ids: set[str] = set()
                partial_chords: list[ChordEvent] = []
                used_original_id = False

                def _next_clip_id(orig_id: str = original.id) -> str:
                    nonlocal used_original_id
                    if not used_original_id:
                        used_original_id = True
                        return orig_id
                    return new_id("chordclip")

                for loop_idx in touched_indices:
                    loop_base = c_start + loop_idx * cycle_dur
                    for ch in original.chords:
                        ch_abs_start = loop_base + ch.start_ticks
                        ch_abs_end = ch_abs_start + ch.duration_ticks
                        emitted_id = ch.id if (loop_idx == 0 and ch.id not in seen_chord_ids) else new_id("chord")
                        if ch_abs_end <= start_ticks:
                            seen_chord_ids.add(emitted_id)
                            partial_chords.append(ch.model_copy(update={"id": emitted_id, "start_ticks": ch_abs_start}))
                        elif ch_abs_start >= end_ticks:
                            seen_chord_ids.add(emitted_id)
                            partial_chords.append(ch.model_copy(update={"id": emitted_id, "start_ticks": max(0, ch_abs_start - ripple)}))
                        elif ch_abs_start < start_ticks and ch_abs_end > end_ticks:
                            seen_chord_ids.add(emitted_id)
                            partial_chords.append(
                                ch.model_copy(
                                    update={
                                        "id": emitted_id,
                                        "start_ticks": ch_abs_start,
                                        "duration_ticks": max(1, ch_abs_end - ch_abs_start - ripple),
                                    }
                                )
                            )
                        elif ch_abs_start < start_ticks:
                            seen_chord_ids.add(emitted_id)
                            partial_chords.append(
                                ch.model_copy(
                                    update={
                                        "id": emitted_id,
                                        "start_ticks": ch_abs_start,
                                        "duration_ticks": max(1, start_ticks - ch_abs_start),
                                    }
                                )
                            )
                        elif ch_abs_end > end_ticks:
                            seen_chord_ids.add(emitted_id)
                            partial_chords.append(
                                ch.model_copy(
                                    update={
                                        "id": emitted_id,
                                        "start_ticks": start_ticks,
                                        "duration_ticks": max(1, ch_abs_end - end_ticks),
                                    }
                                )
                            )

                # If deletion cleanly removed whole cycles with no partial chords left, merge contiguous intact cycles.
                after_start = (c_start + intact_after[0] * cycle_dur - ripple) if intact_after else None
                before_end = (c_start + len(intact_before) * cycle_dur) if intact_before else None
                if intact_before and intact_after and not partial_chords and after_start == before_end:
                    kept_chord_clips.append(
                        ChordClip(
                            id=_next_clip_id(),
                            start_ticks=c_start,
                            duration_ticks=cycle_dur,
                            loop_count=len(intact_before) + len(intact_after) - 1,
                            chords=[ch.model_copy(deep=True) for ch in original.chords],
                        )
                    )
                else:
                    if intact_before:
                        kept_chord_clips.append(
                            ChordClip(
                                id=_next_clip_id(),
                                start_ticks=c_start,
                                duration_ticks=cycle_dur,
                                loop_count=len(intact_before) - 1,
                                chords=[
                                    ch.model_copy(
                                        deep=True,
                                        update={"id": ch.id if ch.id not in seen_chord_ids else new_id("chord")},
                                    )
                                    for ch in original.chords
                                ],
                            )
                        )
                        seen_chord_ids.update(ch.id for ch in kept_chord_clips[-1].chords)
                    if partial_chords:
                        min_start = min(ch.start_ticks for ch in partial_chords)
                        rel_chords = [ch.model_copy(update={"start_ticks": ch.start_ticks - min_start}) for ch in partial_chords]
                        max_rel_end = max(ch.start_ticks + ch.duration_ticks for ch in rel_chords)
                        kept_chord_clips.append(
                            ChordClip(
                                id=_next_clip_id(),
                                start_ticks=min_start,
                                duration_ticks=max(1, max_rel_end),
                                loop_count=0,
                                chords=sorted(rel_chords, key=lambda ch: ch.start_ticks),
                            )
                        )
                    if intact_after:
                        kept_chord_clips.append(
                            ChordClip(
                                id=_next_clip_id(),
                                start_ticks=max(0, after_start or 0),
                                duration_ticks=cycle_dur,
                                loop_count=len(intact_after) - 1,
                                chords=[
                                    ch.model_copy(
                                        deep=True,
                                        update={"id": ch.id if ch.id not in seen_chord_ids else new_id("chord")},
                                    )
                                    for ch in original.chords
                                ],
                            )
                        )
                removed["clips"] += 1
        candidate.chord_track.clips = sorted(kept_chord_clips, key=lambda item: (item.start_ticks, item.id))

    if candidate.video_track and candidate.video_track.clip is not None:
        v_clip = candidate.video_track.clip.model_copy(deep=True)
        v_start = v_clip.start_ticks
        v_end = v_start + v_clip.duration_ticks
        if v_end <= start_ticks:
            pass
        elif v_start >= end_ticks:
            v_clip.start_ticks = max(0, v_start - ripple)
            candidate.video_track.clip = v_clip
        elif v_start >= start_ticks and v_end <= end_ticks:
            candidate.video_track.clip = None
            removed["clips"] += 1
        elif v_start < start_ticks and v_end > end_ticks:
            # Single-clip video track: keep the pre-deletion head segment so no deleted frames replay.
            v_clip.duration_ticks = max(1, start_ticks - v_start)
            v_clip.fade_out_ticks = 0
            v_clip.fade_out_ms = 0
            candidate.video_track.clip = v_clip
            removed["clips"] += 1
        elif v_start < start_ticks:
            v_clip.duration_ticks = max(1, start_ticks - v_start)
            v_clip.fade_out_ticks = 0
            v_clip.fade_out_ms = 0
            candidate.video_track.clip = v_clip
            removed["clips"] += 1
        else:
            v_clip.offset_ticks += end_ticks - v_start
            v_clip.start_ticks = start_ticks
            v_clip.duration_ticks = max(1, v_end - end_ticks)
            v_clip.fade_in_ticks = 0
            v_clip.fade_in_ms = 0
            candidate.video_track.clip = v_clip
            removed["clips"] += 1
        if candidate.video_track.clip is not None:
            vc = candidate.video_track.clip
            vc.fade_in_ticks = min(max(0, vc.fade_in_ticks), vc.duration_ticks)
            vc.fade_out_ticks = min(max(0, vc.fade_out_ticks), max(0, vc.duration_ticks - vc.fade_in_ticks))
            max_fade_ms = max(0, int(math.floor(candidate.tick_duration_seconds(vc.start_ticks, vc.duration_ticks) * 1000.0)))
            vc.fade_in_ms = min(max(0, vc.fade_in_ms), max_fade_ms)
            vc.fade_out_ms = min(max(0, vc.fade_out_ms), max(0, max_fade_ms - vc.fade_in_ms))

    if candidate.signature_map:
        orig_points = [
            (candidate.ticks_for_bar(pt.bar), pt.numerator, pt.denominator)
            for pt in candidate.normalized_signature_map()
        ]

        def _sig_at_orig_tick(tick: int) -> tuple[int, int]:
            active = (orig_points[0][1], orig_points[0][2])
            for pt_tick, num, den in orig_points:
                if pt_tick <= tick:
                    active = (num, den)
                else:
                    break
            return active

        target_events: dict[int, tuple[int, int]] = {}
        for pt_tick, num, den in orig_points:
            if pt_tick < start_ticks:
                target_events[pt_tick] = (num, den)
        target_events[start_ticks] = _sig_at_orig_tick(end_ticks)
        for pt_tick, num, den in orig_points:
            if pt_tick >= end_ticks:
                target_events[max(0, pt_tick - ripple)] = (num, den)

        base_num, base_den = target_events.get(0, (candidate.time_signature.numerator, candidate.time_signature.denominator))
        candidate.time_signature = TimeSignature(numerator=base_num, denominator=base_den)
        rebuilt_sig: list[TimeSignaturePoint] = []
        for t in sorted(target_events):
            if t <= 0:
                continue
            num, den = target_events[t]
            temp_proj = candidate.model_copy(update={"signature_map": list(rebuilt_sig)})
            new_bar = max(1, temp_proj.bar_at_tick(t))
            prev_num, prev_den = (rebuilt_sig[-1].numerator, rebuilt_sig[-1].denominator) if rebuilt_sig else (base_num, base_den)
            if prev_num == num and prev_den == den:
                continue
            if rebuilt_sig and rebuilt_sig[-1].bar == new_bar:
                prior_num, prior_den = (
                    (rebuilt_sig[-2].numerator, rebuilt_sig[-2].denominator)
                    if len(rebuilt_sig) >= 2
                    else (base_num, base_den)
                )
                if prior_num == num and prior_den == den:
                    rebuilt_sig.pop()
                else:
                    rebuilt_sig[-1] = TimeSignaturePoint(bar=new_bar, numerator=num, denominator=den)
            else:
                rebuilt_sig.append(TimeSignaturePoint(bar=new_bar, numerator=num, denominator=den))
        candidate.signature_map = rebuilt_sig

    validate_video_track(candidate)
    validate_project(candidate)
    project.tracks = candidate.tracks
    project.tempo_map = candidate.tempo_map
    project.chord_track = candidate.chord_track
    project.video_track = candidate.video_track
    project.time_signature = candidate.time_signature
    project.signature_map = candidate.signature_map
    project.touch()
    return {"start_ticks": start_ticks, "end_ticks": end_ticks, "ripple_ticks": ripple, "removed": removed}
