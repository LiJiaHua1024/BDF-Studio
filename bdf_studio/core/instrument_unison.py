"""Truthful bounded AI-instrument Unison editing helpers.

ACE documents instrument Unison as multiple AI instruments in one AI Instrument
Track with per-instrument Gain plus global Offset/Spread. It does not document
ranges, distributions, or internal rendering. BDF Studio validates those controls as
explicit bounded approximations and renders each layer independently with the real
open instrument backend.
"""
from __future__ import annotations

from bdf_studio.core.instruments import validate_instrument_name
from bdf_studio.core.models import InstrumentUnisonLayer, Project, Track, TrackType

MAX_INSTRUMENT_UNISON_LAYERS = 8


def _instrument_track(project: Project, track_id: str) -> Track:
    track = project.track(track_id)
    if track.type != TrackType.AI_INSTRUMENT:
        raise ValueError("instrument Unison Mode is available only on AI instrument tracks")
    return track


def validate_instrument_unison(track: Track) -> None:
    if not track.instrument_unison_enabled:
        return
    if not 1 <= len(track.instrument_unison_layers) <= MAX_INSTRUMENT_UNISON_LAYERS:
        raise ValueError(f"enabled instrument unison requires 1-{MAX_INSTRUMENT_UNISON_LAYERS} layers")
    for layer in track.instrument_unison_layers:
        validate_instrument_name(layer.instrument_name)
        if not 0.0 <= float(layer.gain) <= 2.0:
            raise ValueError("instrument unison layer gain must be within [0, 2]")


def configure_instrument_unison(project: Project, track_id: str, enabled=None, offset_ms=None, spread=None) -> Track:
    track = _instrument_track(project, track_id)
    if enabled is not None:
        track.instrument_unison_enabled = bool(enabled)
        if enabled is False:
            # ACE documents that turning Unison off clears its settings.
            track.instrument_unison_layers = []
            track.instrument_unison_offset_ms = 12.0
            track.instrument_unison_spread = 0.5
    if offset_ms is not None:
        value = float(offset_ms)
        if not 0.0 <= value <= 50.0:
            raise ValueError("instrument unison offset must be within 0-50 ms")
        track.instrument_unison_offset_ms = value
    if spread is not None:
        value = float(spread)
        if not 0.0 <= value <= 1.0:
            raise ValueError("instrument unison spread must be normalized in [0, 1]")
        track.instrument_unison_spread = value
    if track.instrument_unison_enabled and not track.instrument_unison_layers:
        track.instrument_unison_layers.append(InstrumentUnisonLayer(instrument_name=validate_instrument_name(track.instrument_name or "violin")))
    validate_instrument_unison(track)
    project.touch()
    return track


def add_instrument_unison_layer(project: Project, track_id: str, instrument_name: str | None = None, gain: float = 1.0) -> InstrumentUnisonLayer:
    track = _instrument_track(project, track_id)
    if len(track.instrument_unison_layers) >= MAX_INSTRUMENT_UNISON_LAYERS:
        raise ValueError(f"at most {MAX_INSTRUMENT_UNISON_LAYERS} instrument unison layers are supported")
    source = track.instrument_unison_layers[-1].instrument_name if track.instrument_unison_layers else (track.instrument_name or "violin")
    layer = InstrumentUnisonLayer(instrument_name=validate_instrument_name(instrument_name or source), gain=float(gain))
    if not 0.0 <= layer.gain <= 2.0:
        raise ValueError("instrument unison layer gain must be within [0, 2]")
    track.instrument_unison_layers.append(layer)
    track.instrument_unison_enabled = True
    validate_instrument_unison(track)
    project.touch()
    return layer


def update_instrument_unison_layer(project: Project, track_id: str, layer_id: str, patch: dict) -> InstrumentUnisonLayer:
    track = _instrument_track(project, track_id)
    layer = next((item for item in track.instrument_unison_layers if item.id == layer_id), None)
    if layer is None:
        raise KeyError(f"instrument unison layer not found: {layer_id}")
    unknown = sorted(set(patch) - {"instrument_name", "gain"})
    if unknown:
        raise ValueError("unsupported instrument unison layer fields: " + ", ".join(unknown))
    original = layer.model_copy(deep=True)
    try:
        if "instrument_name" in patch:
            layer.instrument_name = validate_instrument_name(patch["instrument_name"])
        if "gain" in patch:
            value = float(patch["gain"])
            if not 0.0 <= value <= 2.0:
                raise ValueError("instrument unison layer gain must be within [0, 2]")
            layer.gain = value
        validate_instrument_unison(track)
    except Exception:
        track.instrument_unison_layers = [original if item.id == layer_id else item for item in track.instrument_unison_layers]
        raise
    project.touch()
    return layer


def delete_instrument_unison_layer(project: Project, track_id: str, layer_id: str) -> None:
    track = _instrument_track(project, track_id)
    before = len(track.instrument_unison_layers)
    track.instrument_unison_layers = [layer for layer in track.instrument_unison_layers if layer.id != layer_id]
    if len(track.instrument_unison_layers) == before:
        raise KeyError(f"instrument unison layer not found: {layer_id}")
    if not track.instrument_unison_layers:
        track.instrument_unison_enabled = False
    validate_instrument_unison(track)
    project.touch()


def duplicate_instrument_unison_layer(project: Project, track_id: str, layer_id: str) -> InstrumentUnisonLayer:
    track = _instrument_track(project, track_id)
    index = next((i for i, layer in enumerate(track.instrument_unison_layers) if layer.id == layer_id), -1)
    if index < 0:
        raise KeyError(f"instrument unison layer not found: {layer_id}")
    if len(track.instrument_unison_layers) >= MAX_INSTRUMENT_UNISON_LAYERS:
        raise ValueError(f"at most {MAX_INSTRUMENT_UNISON_LAYERS} instrument unison layers are supported")
    source = track.instrument_unison_layers[index]
    duplicate = InstrumentUnisonLayer(instrument_name=source.instrument_name, gain=source.gain)
    track.instrument_unison_layers.insert(index + 1, duplicate)
    track.instrument_unison_enabled = True
    validate_instrument_unison(track)
    project.touch()
    return duplicate


def reorder_instrument_unison_layer(project: Project, track_id: str, layer_id: str, direction: int) -> None:
    track = _instrument_track(project, track_id)
    index = next((i for i, layer in enumerate(track.instrument_unison_layers) if layer.id == layer_id), -1)
    if index < 0:
        raise KeyError(f"instrument unison layer not found: {layer_id}")
    target = index + (-1 if direction < 0 else 1)
    if not 0 <= target < len(track.instrument_unison_layers):
        raise ValueError("instrument unison layer is already at the edge")
    track.instrument_unison_layers[index], track.instrument_unison_layers[target] = track.instrument_unison_layers[target], track.instrument_unison_layers[index]
    project.touch()


def instrument_unison_preset_snapshot(project: Project, track_id: str) -> dict:
    track = _instrument_track(project, track_id)
    if not track.instrument_unison_enabled or not track.instrument_unison_layers:
        raise ValueError("enable instrument unison before saving a preset")
    validate_instrument_unison(track)
    return {
        "offset_ms": track.instrument_unison_offset_ms,
        "spread": track.instrument_unison_spread,
        "layers": [{"instrument_name": layer.instrument_name, "gain": layer.gain} for layer in track.instrument_unison_layers],
    }


def apply_instrument_unison_preset(project: Project, track_id: str, preset) -> Track:
    track = _instrument_track(project, track_id)
    track.instrument_unison_enabled = True
    track.instrument_unison_offset_ms = float(preset.offset_ms)
    track.instrument_unison_spread = float(preset.spread)
    track.instrument_unison_layers = [
        InstrumentUnisonLayer(instrument_name=validate_instrument_name(layer.instrument_name), gain=float(layer.gain))
        for layer in preset.layers
    ]
    validate_instrument_unison(track)
    project.touch()
    return track
