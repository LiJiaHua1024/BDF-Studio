"""Persistent native desktop window layout state."""
from __future__ import annotations

import copy
import json
import logging
import math
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from bdf_studio.core.desktop_logging import default_data_dir
from bdf_studio.core.platform_utils import atomic_write_text, read_text_shared

logger = logging.getLogger(__name__)

DESKTOP_STATE_SCHEMA_VERSION = 1
SUBWINDOW_STATE_KINDS = ("mixer", "video", "setup", "jobs")
MAX_WINDOW_DIMENSION = 20000
MAX_PROJECT_ID_LENGTH = 512


def desktop_state_path(data_dir: str | Path | None = None) -> Path:
    """Return the canonical desktop window-state file path."""
    base = Path(data_dir) if data_dir is not None else default_data_dir()
    return base / "desktop_state.json"


def default_desktop_state() -> dict[str, Any]:
    return {
        "version": DESKTOP_STATE_SCHEMA_VERSION,
        "restore_subwindows": True,
        "main": {},
        "subwindows": {},
    }


def _parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return default
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"false", "0", "no", "off", ""}:
            return False
        if lowered in {"true", "1", "yes", "on"}:
            return True
    return default


def _finite_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)):
        return None
    return int(round(float(value)))


def normalize_window_state(raw: Any) -> dict[str, Any]:
    """Keep only schema-owned, finite values from one persisted window record."""
    if not isinstance(raw, dict):
        return {}
    normalized: dict[str, Any] = {}
    for key in ("x", "y", "width", "height"):
        number = _finite_int(raw.get(key))
        if number is not None:
            if key in {"width", "height"}:
                if number <= 0 or number > MAX_WINDOW_DIMENSION:
                    continue
            elif abs(number) > MAX_WINDOW_DIMENSION:
                continue
            normalized[key] = number
    if "maximized" in raw:
        normalized["maximized"] = _parse_bool(raw.get("maximized"))
    if "open" in raw:
        normalized["open"] = _parse_bool(raw.get("open"))
    project_id = raw.get("project_id")
    if isinstance(project_id, str) and project_id.strip():
        normalized["project_id"] = project_id.strip()[:MAX_PROJECT_ID_LENGTH]
    return normalized


def normalize_desktop_state(raw: Any) -> dict[str, Any]:
    state = default_desktop_state()
    if not isinstance(raw, dict):
        return state
    state["restore_subwindows"] = _parse_bool(raw.get("restore_subwindows", True), default=True)
    state["main"] = normalize_window_state(raw.get("main"))
    raw_subwindows = raw.get("subwindows")
    if isinstance(raw_subwindows, dict):
        for kind in SUBWINDOW_STATE_KINDS:
            normalized = normalize_window_state(raw_subwindows.get(kind))
            if normalized:
                state["subwindows"][kind] = normalized
    raw_zoom = raw.get("zoom")
    if not isinstance(raw_zoom, bool) and isinstance(raw_zoom, (int, float)) and math.isfinite(float(raw_zoom)):
        state["zoom"] = max(0.8, min(1.6, round(float(raw_zoom), 2)))
    return state


def load_desktop_state(path: str | Path) -> dict[str, Any]:
    """Load state defensively; corrupt or unreadable files must never block startup."""
    target = Path(path)
    try:
        raw_text = read_text_shared(target, encoding="utf-8")
    except FileNotFoundError:
        return default_desktop_state()
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Unable to read desktop state %s: %s", target, exc)
        return default_desktop_state()
    try:
        raw = json.loads(raw_text)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring corrupt desktop state %s: %s", target, exc)
        return default_desktop_state()
    return normalize_desktop_state(raw)


def normalize_screens(screens: Iterable[Any] | None) -> list[dict[str, int]]:
    """Convert desktop Screen objects or plain mappings into logical rectangles."""
    rectangles: list[dict[str, int]] = []
    for screen in screens or []:
        if isinstance(screen, dict):
            values = {key: screen.get(key) for key in ("x", "y", "width", "height")}
        else:
            values = {key: getattr(screen, key, None) for key in ("x", "y", "width", "height")}
        converted = {key: _finite_int(value) for key, value in values.items()}
        if any(converted[key] is None for key in ("x", "y", "width", "height")):
            continue
        if converted["width"] <= 0 or converted["height"] <= 0:
            continue
        rectangles.append({key: int(converted[key]) for key in ("x", "y", "width", "height")})
    return rectangles


def _intersection_size(
    x: int,
    y: int,
    width: int,
    height: int,
    screen: dict[str, int],
) -> tuple[int, int]:
    overlap_width = min(x + width, screen["x"] + screen["width"]) - max(x, screen["x"])
    overlap_height = min(y + height, screen["y"] + screen["height"]) - max(y, screen["y"])
    return max(0, overlap_width), max(0, overlap_height)


def rectangle_has_usable_visibility(
    x: int,
    y: int,
    width: int,
    height: int,
    screens: Iterable[dict[str, int]],
) -> bool:
    """Return whether enough frame and top drag strip are visible on any current screen."""
    rectangles = list(screens)
    if not rectangles:
        return False
    required_width = min(120, max(40, width // 4))
    required_height = min(80, max(32, height // 4))
    strip_height = min(40, height)
    strip_required_width = min(64, width)
    strip_required_height = min(12, strip_height)
    for screen in rectangles:
        overlap_width, overlap_height = _intersection_size(x, y, width, height, screen)
        body_visible = overlap_width >= required_width and overlap_height >= required_height
        strip_width, strip_overlap_height = _intersection_size(x, y, width, strip_height, screen)
        strip_visible = strip_width >= strip_required_width and strip_overlap_height >= strip_required_height
        if body_visible and strip_visible:
            return True
    return False


def centered_rectangle(
    width: int,
    height: int,
    screens: Iterable[dict[str, int]],
) -> tuple[int | None, int | None]:
    rectangles = list(screens)
    if not rectangles:
        return None, None
    screen = next(
        (
            candidate
            for candidate in rectangles
            if candidate["x"] <= 0 < candidate["x"] + candidate["width"]
            and candidate["y"] <= 0 < candidate["y"] + candidate["height"]
        ),
        rectangles[0],
    )
    x = screen["x"] + (screen["width"] - width) // 2
    if height >= screen["height"]:
        y = screen["y"]
    else:
        y = screen["y"] + (screen["height"] - height) // 2
    return x, y


def _clamped_dimension(value: int, minimum: int) -> int:
    return max(int(minimum), min(MAX_WINDOW_DIMENSION, int(value)))


def resolve_window_geometry(
    saved: dict[str, Any] | None,
    screens: Iterable[Any] | None,
    *,
    default_width: int,
    default_height: int,
    min_width: int = 200,
    min_height: int = 100,
) -> dict[str, Any]:
    """Resolve a persisted rectangle into safe create_window kwargs.

    The returned normal rectangle is retained even for maximized windows; the native
    shell passes both the rectangle and ``maximized`` at creation so restoring from
    maximized later returns to the intended normal size.
    """
    rectangles = normalize_screens(screens)
    width = _clamped_dimension(default_width, min_width)
    height = _clamped_dimension(default_height, min_height)
    x: int | None = None
    y: int | None = None
    maximized = False
    had_saved_position = False

    if saved:
        saved_width = _finite_int(saved.get("width"))
        saved_height = _finite_int(saved.get("height"))
        if saved_width is not None and saved_width > 0:
            width = _clamped_dimension(saved_width, min_width)
        if saved_height is not None and saved_height > 0:
            height = _clamped_dimension(saved_height, min_height)
        saved_x = _finite_int(saved.get("x"))
        saved_y = _finite_int(saved.get("y"))
        maximized = _parse_bool(saved.get("maximized", False))
        if saved_x is not None and saved_y is not None:
            x, y = saved_x, saved_y
            had_saved_position = True

    if had_saved_position and rectangles:
        assert x is not None and y is not None
        if not rectangle_has_usable_visibility(x, y, width, height, rectangles):
            x, y = centered_rectangle(width, height, rectangles)
    elif not had_saved_position and saved:
        x, y = centered_rectangle(width, height, rectangles)

    return {
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "maximized": maximized,
    }


class DesktopStateStore:
    """Thread-safe debounced writer for the desktop shell layout file."""

    def __init__(self, path: str | Path, *, debounce_seconds: float = 0.5) -> None:
        self.path = Path(path)
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self._state = load_desktop_state(self.path)
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._dirty = False
        self._revision = 0
        self._written_revision = 0
        self._writes_inflight = 0
        self._writes_done = threading.Condition(self._lock)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)

    def window_state(self, kind: str) -> dict[str, Any]:
        normalized = str(kind or "").strip().lower()
        with self._lock:
            if normalized == "main":
                return copy.deepcopy(self._state.get("main") or {})
            return copy.deepcopy((self._state.get("subwindows") or {}).get(normalized) or {})

    def open_subwindows(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                kind: copy.deepcopy(value)
                for kind, value in (self._state.get("subwindows") or {}).items()
                if isinstance(value, dict) and value.get("open") is True
            }

    def restore_subwindows_enabled(self) -> bool:
        with self._lock:
            return bool(self._state.get("restore_subwindows", True))

    def set_restore_subwindows(self, enabled: bool) -> None:
        with self._lock:
            if bool(self._state.get("restore_subwindows", True)) == bool(enabled):
                return
            self._state["restore_subwindows"] = bool(enabled)
            self._mark_dirty_locked()
        self._schedule_write()

    def record_window_geometry(self, kind: str, geometry: dict[str, Any]) -> None:
        normalized = str(kind or "").strip().lower()
        if not normalized:
            return
        updates: dict[str, Any] = {}
        for key in ("x", "y", "width", "height"):
            number = _finite_int(geometry.get(key))
            if number is None:
                continue
            if key in {"width", "height"} and (number <= 0 or number > MAX_WINDOW_DIMENSION):
                continue
            if key in {"x", "y"} and abs(number) > MAX_WINDOW_DIMENSION:
                continue
            updates[key] = number
        if "maximized" in geometry:
            updates["maximized"] = _parse_bool(geometry.get("maximized"))
        if not updates:
            return
        with self._lock:
            if normalized == "main":
                target = self._state.setdefault("main", {})
            else:
                if normalized not in SUBWINDOW_STATE_KINDS:
                    return
                target = self._state.setdefault("subwindows", {}).setdefault(normalized, {})
            if any(target.get(key) != value for key, value in updates.items()):
                target.update(updates)
                self._mark_dirty_locked()
        self._schedule_write()

    def record_subwindow_open(
        self,
        kind: str,
        open: bool,
        *,
        project_id: str | None = None,
    ) -> None:
        normalized = str(kind or "").strip().lower()
        if normalized not in SUBWINDOW_STATE_KINDS:
            return
        with self._lock:
            target = self._state.setdefault("subwindows", {}).setdefault(normalized, {})
            changed = target.get("open") != bool(open)
            target["open"] = bool(open)
            if isinstance(project_id, str) and project_id.strip():
                cleaned = project_id.strip()[:MAX_PROJECT_ID_LENGTH]
                changed = changed or target.get("project_id") != cleaned
                target["project_id"] = cleaned
            if changed:
                self._mark_dirty_locked()
        self._schedule_write()

    def _mark_dirty_locked(self) -> None:
        self._dirty = True
        self._revision += 1

    def _snapshot_for_write_locked(self) -> tuple[int, dict[str, Any]]:
        self._dirty = False
        self._writes_inflight += 1
        return self._revision, copy.deepcopy(self._state)

    def _schedule_write(self) -> None:
        snapshot: tuple[int, dict[str, Any]] | None = None
        with self._lock:
            if not self._dirty:
                return
            if self.debounce_seconds <= 0:
                snapshot = self._snapshot_for_write_locked()
            elif self._timer is None:
                self._timer = threading.Timer(self.debounce_seconds, self._write_from_timer)
                self._timer.daemon = True
                self._timer.start()
        if snapshot is not None:
            self._write_snapshot(snapshot)

    def _write_from_timer(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer = None
            if not self._dirty:
                return
            snapshot = self._snapshot_for_write_locked()
        self._write_snapshot(snapshot)

    def _write_snapshot(self, snapshot: tuple[int, dict[str, Any]]) -> None:
        revision, payload = snapshot
        try:
            with self._write_lock:
                if revision <= self._written_revision:
                    return
                try:
                    atomic_write_text(
                        self.path,
                        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    )
                except OSError as exc:
                    logger.warning("Unable to write desktop state %s: %s", self.path, exc)
                    with self._lock:
                        if self._revision == revision:
                            self._dirty = True
                    return
                self._written_revision = revision
        finally:
            with self._writes_done:
                self._writes_inflight -= 1
                self._writes_done.notify_all()

    def flush(self) -> None:
        """Write pending state immediately and wait for any write already in flight."""
        direct_attempts = 0
        while True:
            snapshot: tuple[int, dict[str, Any]] | None = None
            with self._writes_done:
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                if self._dirty:
                    snapshot = self._snapshot_for_write_locked()
            if snapshot is not None:
                self._write_snapshot(snapshot)
                direct_attempts += 1
            with self._writes_done:
                while self._writes_inflight:
                    self._writes_done.wait()
                if not self._dirty or direct_attempts >= 3:
                    return

    def close(self) -> None:
        self.flush()
