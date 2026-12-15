"""Durable playback-loop metadata patching shared by agent surfaces."""
from __future__ import annotations

from typing import Any

from bdf_studio.core.models import Project


def _endpoint(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"playback loop {field} must be a nonnegative integer tick")
    return value


def patch_playback_loop(
    project: Project,
    start_ticks: int | None = None,
    end_ticks: int | None = None,
    enabled: bool | None = None,
    clear: bool = False,
) -> dict[str, int | bool] | None:
    """Atomically patch or clear the durable playback loop without replacing the project."""
    if clear and (start_ticks is not None or end_ticks is not None or enabled is not None):
        raise ValueError("cannot combine playback-loop clear with range or enabled fields")
    metadata = dict(project.metadata or {})
    if clear:
        metadata.pop("playback_loop", None)
        project.metadata = metadata
        return None

    raw = metadata.get("playback_loop")
    current = raw if isinstance(raw, dict) else {}
    if start_ticks is None:
        start_ticks = current.get("start") if isinstance(current.get("start"), int) and not isinstance(current.get("start"), bool) else None
    if end_ticks is None:
        end_ticks = current.get("end") if isinstance(current.get("end"), int) and not isinstance(current.get("end"), bool) else None
    if start_ticks is None or end_ticks is None:
        raise ValueError("playback loop requires both start_ticks and end_ticks when no valid stored loop exists")
    start = _endpoint(start_ticks, "start_ticks")
    end = _endpoint(end_ticks, "end_ticks")
    if end <= start:
        raise ValueError("playback loop end_ticks must be greater than start_ticks")
    if enabled is not None and not isinstance(enabled, bool):
        raise ValueError("playback loop enabled must be a boolean")
    current_enabled = current.get("enabled")
    effective_enabled = enabled if enabled is not None else (current_enabled if isinstance(current_enabled, bool) else True)
    loop = {"start": start, "end": end, "enabled": effective_enabled}
    metadata["playback_loop"] = loop
    project.metadata = metadata
    return loop
