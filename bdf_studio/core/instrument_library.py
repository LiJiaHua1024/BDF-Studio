"""Local persistent AI-instrument Unison presets.

ACE documents cloud/account-linked Unison presets. BDF Studio intentionally stores
user presets locally; no ACE cloud sync or proprietary premade preset content is
claimed.
"""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel, Field

from bdf_studio.core.instruments import validate_instrument_name
from bdf_studio.core.models import new_id
from bdf_studio.core.platform_utils import atomic_write_text, exclusive_file_lock, read_text_shared

MAX_LAYERS = 8


class InstrumentUnisonPresetLayer(BaseModel):
    instrument_name: str
    gain: float = Field(default=1.0, ge=0.0, le=2.0)


class InstrumentUnisonPreset(BaseModel):
    id: str = Field(default_factory=lambda: new_id("instrumentunisonpreset"))
    name: str
    tags: list[str] = Field(default_factory=list)
    offset_ms: float = Field(default=12.0, ge=0.0, le=50.0)
    spread: float = Field(default=0.5, ge=0.0, le=1.0)
    layers: list[InstrumentUnisonPresetLayer]
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)
    storage_scope: str = "local-bdf-studio"


def validate_instrument_preset_fields(name: str, tags: list[str] | None, offset_ms: float, spread: float, layers: list[dict]) -> dict:
    name = str(name).strip()
    if not name:
        raise ValueError("instrument unison preset name must not be empty")
    if len(name) > 80:
        raise ValueError("instrument unison preset name must be at most 80 characters")
    clean_tags = []
    for tag in tags or []:
        tag = str(tag).strip()
        if tag and len(tag) <= 32 and tag not in clean_tags:
            clean_tags.append(tag)
    if len(clean_tags) > 12:
        raise ValueError("at most 12 instrument unison preset tags are supported")
    offset_ms = float(offset_ms)
    spread = float(spread)
    if not 0.0 <= offset_ms <= 50.0:
        raise ValueError("instrument unison preset offset must be within 0-50 ms")
    if not 0.0 <= spread <= 1.0:
        raise ValueError("instrument unison preset spread must be normalized in [0, 1]")
    if not 1 <= len(layers) <= MAX_LAYERS:
        raise ValueError(f"instrument unison preset requires 1-{MAX_LAYERS} layers")
    clean_layers = []
    for layer in layers:
        item = InstrumentUnisonPresetLayer.model_validate(layer)
        item.instrument_name = validate_instrument_name(item.instrument_name)
        clean_layers.append(item)
    return {"name": name, "tags": clean_tags, "offset_ms": offset_ms, "spread": spread, "layers": clean_layers}


_ROOT_LOCK_GUARD = threading.Lock()
_ROOT_LOCKS: dict[Path, threading.RLock] = {}
_THREAD_LOCK_STATE = threading.local()


def _thread_lock_for_root(root: Path) -> threading.RLock:
    resolved = Path(root).resolve(strict=False)
    with _ROOT_LOCK_GUARD:
        lock = _ROOT_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _ROOT_LOCKS[resolved] = lock
        return lock


@contextmanager
def _lock_for_root(root: Path) -> Iterator[None]:
    resolved = Path(root).resolve(strict=False)
    lock = _thread_lock_for_root(resolved)
    depths: dict[Path, int] | None = getattr(_THREAD_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _THREAD_LOCK_STATE.depths = depths
    with lock:
        depth = depths.get(resolved, 0)
        if depth == 0:
            with exclusive_file_lock(resolved / ".instrument_library.lock"):
                depths[resolved] = 1
                try:
                    yield
                finally:
                    depths.pop(resolved, None)
        else:
            depths[resolved] = depth + 1
            try:
                yield
            finally:
                depths[resolved] = depth


class InstrumentLibrary:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.presets_path = self.root / "instrument_unison_presets.json"
        self._lock_root = self.root
        self._lock = _thread_lock_for_root(self.root)

    def _load(self) -> list[InstrumentUnisonPreset]:
        with _lock_for_root(self._lock_root):
            if not self.presets_path.exists():
                return []
            try:
                raw = json.loads(read_text_shared(self.presets_path, encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"instrument unison presets file is unreadable or corrupt: {self.presets_path.name}") from exc
            if not isinstance(raw, list):
                raise ValueError(f"instrument unison presets file is corrupt: expected a list in {self.presets_path.name}")
            return [InstrumentUnisonPreset.model_validate(item) for item in raw]

    def _save(self, presets: list[InstrumentUnisonPreset]) -> None:
        with _lock_for_root(self._lock_root):
            atomic_write_text(
                self.presets_path,
                json.dumps([preset.model_dump(mode="json") for preset in presets], ensure_ascii=False, indent=2),
            )

    def list_presets(self) -> list[InstrumentUnisonPreset]:
        with _lock_for_root(self._lock_root):
            return sorted(self._load(), key=lambda preset: preset.updated_at, reverse=True)

    def get_preset(self, preset_id: str) -> InstrumentUnisonPreset:
        with _lock_for_root(self._lock_root):
            for preset in self._load():
                if preset.id == preset_id:
                    return preset
        raise KeyError(f"instrument unison preset not found: {preset_id}")

    def save_preset(self, name: str, tags: list[str] | None, offset_ms: float, spread: float, layers: list[dict]) -> InstrumentUnisonPreset:
        fields = validate_instrument_preset_fields(name, tags, offset_ms, spread, layers)
        now = time.time()
        preset = InstrumentUnisonPreset(id=new_id("instrumentunisonpreset"), created_at=now, updated_at=now, **fields)
        with _lock_for_root(self._lock_root):
            presets = self._load()
            presets.append(preset)
            self._save(presets)
            return preset

    def update_preset(self, preset_id: str, name: str | None = None, tags: list[str] | None = None) -> InstrumentUnisonPreset:
        with _lock_for_root(self._lock_root):
            presets = self._load()
            for index, preset in enumerate(presets):
                if preset.id != preset_id:
                    continue
                candidate = preset.model_copy(update={"name": preset.name if name is None else name, "tags": preset.tags if tags is None else tags, "updated_at": time.time()})
                fields = validate_instrument_preset_fields(candidate.name, candidate.tags, candidate.offset_ms, candidate.spread, [layer.model_dump(mode="json") for layer in candidate.layers])
                candidate = candidate.model_copy(update=fields)
                presets[index] = candidate
                self._save(presets)
                return candidate
        raise KeyError(f"instrument unison preset not found: {preset_id}")

    def delete_preset(self, preset_id: str) -> InstrumentUnisonPreset:
        with _lock_for_root(self._lock_root):
            presets = self._load()
            for index, preset in enumerate(presets):
                if preset.id == preset_id:
                    presets.pop(index)
                    self._save(presets)
                    return preset
        raise KeyError(f"instrument unison preset not found: {preset_id}")
