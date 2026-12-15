"""Durable per-project speech-storyboard persistence shared by REST, CLI, and MCP."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bdf_studio.core.platform_utils import atomic_write_text
from bdf_studio.core.speech import validate_storyboard_rows


def speech_storyboard_path(data_root: Path, project_id: str) -> Path:
    return Path(data_root) / "speech_storyboards" / f"{project_id}.json"


def serialize_storyboard_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    validated = validate_storyboard_rows(rows, allow_empty=True)
    return [
        {"voice": row.voice, "text": row.text, "speed": row.speed, "pitch": row.pitch, "pause_after_ms": row.pause_after_ms}
        for row in validated
    ]


def load_speech_storyboard_rows(data_root: Path, project_id: str) -> list[dict[str, Any]]:
    path = speech_storyboard_path(data_root, project_id)
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload.get("rows") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return []
        return serialize_storyboard_rows(rows)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        return []


def save_speech_storyboard_rows(data_root: Path, project_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    serialized = serialize_storyboard_rows(rows)
    path = speech_storyboard_path(data_root, project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"rows": serialized}, ensure_ascii=False, indent=2) + "\n")
    return serialized
