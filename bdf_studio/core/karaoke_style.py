"""Validation and durable patching for lyric-video karaoke style metadata."""
from __future__ import annotations

import math
import re
from typing import Any

from bdf_studio.core.models import Project

_INT_FIELDS = {
    "font_size": (36, 96),
    "lane_spacing": (52, 112),
    "outline_width": (0, 8),
    "shadow_depth": (0, 6),
    "letter_spacing": (0, 8),
    "lane_font_step": (0, 12),
    "visualizer_height": (72, 240),
}
_FLOAT_FIELDS = {"visualizer_opacity": (0.2, 0.9)}
_BOOL_FIELDS = {"background_motion", "show_title", "show_brand", "lyric_bold"}
KARAOKE_SCENE_TEMPLATE_IDS = frozenset(
    {
        "custom",
        "stage-lights",
        "aurora-pop",
        "broadcast-clean",
        "minimal-focus",
        "minimal-lyric-card",
        "vertical-karaoke",
        "vinyl-spectrum",
        "live-stage-pulse",
    }
)
_ENUM_FIELDS = {
    "background_theme": {"midnight", "ember", "forest", "monochrome"},
    "lyric_position": {"bottom", "center", "top"},
    "background_effect": {"clean", "texture", "grid", "stage", "aurora", "broadcast", "minimal_card", "vertical_card", "vinyl", "stage_pulse"},
    "aspect_ratio": {"16:9", "9:16"},
    "scene_template": set(KARAOKE_SCENE_TEMPLATE_IDS),
    "visualizer": {"off", "waveform", "spectrum"},
    "visualizer_position": {"bottom", "center", "top"},
}
_COLOR_FIELDS = {"sung_color", "unsung_color", "primary_color", "accent_color", "visualizer_color"}
_TEXT_FIELDS = {"font_family"}
_ALLOWED_FIELDS = set(_INT_FIELDS) | set(_FLOAT_FIELDS) | _BOOL_FIELDS | set(_ENUM_FIELDS) | _COLOR_FIELDS | _TEXT_FIELDS


def validate_karaoke_style_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate one agent-supplied karaoke style patch before any project mutation."""
    if not isinstance(patch, dict):
        raise ValueError("karaoke style patch must be an object")
    validated: dict[str, Any] = {}
    for key, value in patch.items():
        if key not in _ALLOWED_FIELDS:
            raise ValueError(f"unknown karaoke style field: {key}")
        if key in _INT_FIELDS:
            minimum, maximum = _INT_FIELDS[key]
            if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
                raise ValueError(f"karaoke style {key} must be an integer from {minimum} to {maximum}")
        elif key in _FLOAT_FIELDS:
            minimum, maximum = _FLOAT_FIELDS[key]
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(float(value)) or not minimum <= float(value) <= maximum:
                raise ValueError(f"karaoke style {key} must be a finite number from {minimum} to {maximum}")
            value = float(value)
        elif key in _BOOL_FIELDS:
            if not isinstance(value, bool):
                raise ValueError(f"karaoke style {key} must be a boolean")
        elif key in _ENUM_FIELDS:
            if not isinstance(value, str) or value not in _ENUM_FIELDS[key]:
                choices = ", ".join(sorted(_ENUM_FIELDS[key]))
                raise ValueError(f"karaoke style {key} must be one of: {choices}")
        elif key in _COLOR_FIELDS:
            if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                raise ValueError(f"karaoke style {key} must be a #RRGGBB color")
            value = value.lower()
        elif key in _TEXT_FIELDS:
            if not isinstance(value, str) or len(value.strip()) > 80 or any(ord(ch) < 32 or ch in ",\r\n\t" for ch in value):
                raise ValueError(f"karaoke style {key} must be text of at most 80 characters without commas or control characters")
            value = value.strip()
        validated[key] = value
    return validated


def patch_project_karaoke_style(project: Project, patch: dict[str, Any]) -> dict[str, Any]:
    """Merge one fully validated style patch into durable project metadata."""
    validated = validate_karaoke_style_patch(patch)
    metadata = dict(project.metadata or {})
    current = metadata.get("karaoke_style")
    style = dict(current) if isinstance(current, dict) else {}
    style.update(validated)
    metadata["karaoke_style"] = style
    project.metadata = metadata
    return style
