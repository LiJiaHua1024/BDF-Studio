"""Input-shape validation helpers for raw structured editing payloads."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from bdf_studio.core.models import Note, Phoneme, PitchPoint, Vibrato


def validate_payload_object_fields(payload: dict[str, Any], model: type[BaseModel], label: str, *, forbidden: set[str] | None = None) -> None:
    """Reject silent raw-object editing typos before model construction or mutation."""
    if not isinstance(payload, dict):
        raise ValueError(f"{label} payload must be an object")
    keys = set(payload)
    blocked = sorted(keys & (forbidden or set()))
    if blocked:
        details = ", ".join(blocked)
        raise ValueError(f"server-owned {label} id cannot be supplied through this editing payload: {details}")
    unknown = sorted(keys - set(model.model_fields))
    if unknown:
        raise ValueError(f"unknown {label} fields: " + ", ".join(unknown))


def _validate_nested_payload_list(value: Any, model: type[BaseModel], label: str) -> None:
    if value is None:
        return
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array")
    for index, item in enumerate(value):
        if isinstance(item, model):
            continue
        validate_payload_object_fields(item, model, f"{label} {index + 1}")


def validate_vocal_paste_note_payload(payload: dict[str, Any]) -> None:
    """Reject silent typos in one serialized vocal note before paste mutation."""
    validate_payload_object_fields(payload, Note, "vocal paste note")
    _validate_nested_payload_list(payload.get("phonemes"), Phoneme, "vocal paste note phoneme")
    _validate_nested_payload_list(payload.get("pitch_curve"), PitchPoint, "vocal paste note pitch curve")
    vibrato = payload.get("vibrato")
    if vibrato is not None and not isinstance(vibrato, Vibrato):
        validate_payload_object_fields(vibrato, Vibrato, "vocal paste note vibrato")


def coerce_vocal_paste_notes(raw_notes: list[dict[str, Any] | Note]) -> list[Note]:
    """Validate and construct pasted notes while preserving copied ids for later reminting."""
    notes: list[Note] = []
    for raw in raw_notes:
        if isinstance(raw, Note):
            notes.append(raw)
            continue
        validate_vocal_paste_note_payload(raw)
        notes.append(Note.model_validate(raw))
    return notes
