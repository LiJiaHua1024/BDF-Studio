"""Input-shape validation helpers for raw structured editing payloads."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel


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
