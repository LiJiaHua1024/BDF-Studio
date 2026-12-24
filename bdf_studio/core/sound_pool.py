"""Durable per-project Sound Generator history pool.

Every completed sound generation records one immutable entry so past results can
be auditioned, renamed, reused without regeneration, or deleted. Entries copy
the real output audio into the pool store: referencing transient render outputs
would silently rot when render caches are cleaned. This is local-only history —
no cloud library, community sharing, or ACE proprietary sound catalog behavior.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import soundfile as sf

from bdf_studio.core.audio_file_imports import (
    copy_audio_imports_to_uploads,
    place_imported_audio_file_batch,
)

from .models import new_id
from .platform_utils import (
    atomic_copy_file,
    atomic_write_text,
    exclusive_file_lock,
    read_text_shared,
    safe_project_id,
    sanitize_filename_component,
)

class _PoolLockBox:
    __slots__ = ("lock", "__weakref__")

    def __init__(self) -> None:
        self.lock = threading.RLock()


MAX_POOL_AUDIO_BYTES = 100 * 1024 * 1024
MAX_POOL_ENTRIES = 256
MAX_POOL_TOTAL_BYTES = 1024 * 1024 * 1024
_POOL_LOCKS: weakref.WeakValueDictionary[Path, _PoolLockBox] = weakref.WeakValueDictionary()
_POOL_LOCKS_GUARD = threading.Lock()


@contextmanager
def _pool_lock(root: Path) -> Iterator[None]:
    resolved = Path(root).resolve()
    with _POOL_LOCKS_GUARD:
        box = _POOL_LOCKS.get(resolved)
        if box is None:
            box = _PoolLockBox()
            _POOL_LOCKS[resolved] = box
    with box.lock, exclusive_file_lock(resolved / ".index.lock"):
        yield


def pool_root(data_root: Path, project_id: str) -> Path:
    safe_id = safe_project_id(project_id)
    base = (Path(data_root) / "sound_pool").resolve()
    target = (base / safe_id).resolve()
    if not target.is_relative_to(base):
        raise ValueError("Invalid project id")
    return target


def _index_path(root: Path) -> Path:
    return root / "index.json"


def load_pool_index(root: Path) -> list[dict[str, Any]]:
    path = _index_path(root)
    if not path.exists():
        return []
    try:
        raw = json.loads(read_text_shared(path, encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"sound pool index is unreadable or corrupt: {path.name}") from exc
    if not isinstance(raw, list):
        raise ValueError(f"sound pool index is corrupt: expected a list in {path.name}")
    return [entry for entry in raw if isinstance(entry, dict) and entry.get("id") and entry.get("file")]


def save_pool_index(root: Path, entries: list[dict[str, Any]]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    atomic_write_text(_index_path(root), json.dumps(entries, ensure_ascii=False, indent=2))


def record_pool_entry(data_root: Path, project_id: str, output_path: Path, metadata: dict[str, Any]) -> dict[str, Any]:
    """Copy one completed generation output into the pool and append its metadata."""
    source = Path(output_path)
    if not source.exists():
        raise ValueError("cannot record a sound pool entry without a completed output file")
    if source.stat().st_size > MAX_POOL_AUDIO_BYTES:
        raise ValueError("generated sound is too large for the local history pool")
    info = sf.info(str(source))
    if info.frames <= 0 or info.samplerate <= 0:
        raise ValueError("generated sound output is empty or invalid")
    root = pool_root(data_root, project_id)
    root.mkdir(parents=True, exist_ok=True)
    entry_id = new_id("soundpool")
    file_name = f"{entry_id}.wav"
    dest = root / file_name
    source_size = source.stat().st_size
    try:
        with _pool_lock(root):
            entries = load_pool_index(root)
            if len(entries) >= MAX_POOL_ENTRIES:
                raise ValueError(f"sound pool capacity limit reached ({MAX_POOL_ENTRIES} entries); delete older entries first")
            existing_bytes = sum(
                (root / str(item.get("file") or "")).stat().st_size
                for item in entries
                if item.get("file") and (root / str(item.get("file"))).is_file()
            )
            if existing_bytes + source_size > MAX_POOL_TOTAL_BYTES:
                raise ValueError("sound pool total storage capacity exceeded (1 GiB); delete older entries first")
            atomic_copy_file(source, dest)
            entry = {
                "id": entry_id,
                "name": str(metadata.get("name") or "").strip() or str(metadata.get("prompt") or "Generated sound")[:80],
                "prompt": str(metadata.get("prompt") or ""),
                "duration_seconds": round(float(info.frames) / float(info.samplerate), 6),
                "loop_ready": bool(metadata.get("loop_ready")),
                "loop_crossfade_ms": float(metadata.get("loop_crossfade_ms") or 0.0),
                "loop_beats": int(metadata.get("loop_beats") or 0),
                "pitch": float(metadata.get("pitch") or 0.0),
                "loudness": float(metadata.get("loudness") or 1.0),
                "reference_used": bool(metadata.get("reference_used")),
                "file": file_name,
                "source_job_id": str(metadata.get("source_job_id") or ""),
                "created_at": float(time.time()),
            }
            entries.append(entry)
            save_pool_index(root, entries)
        return entry
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def find_pool_entry(root: Path, entry_id: str) -> dict[str, Any]:
    for entry in load_pool_index(root):
        if entry.get("id") == entry_id:
            return entry
    raise KeyError("sound pool entry not found")


def resolve_pool_audio(root: Path, entry_id: str) -> Path:
    entry = find_pool_entry(root, entry_id)
    safe = sanitize_filename_component(str(entry.get("file") or ""), fallback="", preserve_spaces=False)
    path = (root / safe).resolve()
    if not safe or path.parent != root.resolve() or not path.exists():
        raise KeyError("sound pool entry audio is missing")
    return path


def rename_pool_entry(root: Path, entry_id: str, name: str) -> dict[str, Any]:
    cleaned = " ".join(str(name or "").split())
    if not cleaned:
        raise ValueError("sound pool entry name must be non-empty")
    if len(cleaned) > 120:
        raise ValueError("sound pool entry name must be at most 120 characters")
    with _pool_lock(root):
        entries = load_pool_index(root)
        for entry in entries:
            if entry.get("id") == entry_id:
                entry["name"] = cleaned
                save_pool_index(root, entries)
                return entry
    raise KeyError("sound pool entry not found")


def delete_pool_entry(root: Path, entry_id: str) -> None:
    with _pool_lock(root):
        entries = load_pool_index(root)
        remaining = [entry for entry in entries if entry.get("id") != entry_id]
        if len(remaining) == len(entries):
            raise KeyError("sound pool entry not found")
        target = next(entry for entry in entries if entry.get("id") == entry_id)
        save_pool_index(root, remaining)
    try:
        raw_file = str(target.get("file") or "")
        safe_name = sanitize_filename_component(raw_file, fallback="", preserve_spaces=True)
        if safe_name and safe_name == raw_file:
            candidate = (root / safe_name).resolve()
            if candidate.parent == root.resolve() and not (root / safe_name).is_symlink():
                candidate.unlink(missing_ok=True)
    except OSError:
        pass


def place_pool_entry_in_project(project, data_root: Path, uploads: Path, entry_id: str, arrangement_start_ticks: int, target_track_id: str | None = None) -> dict[str, Any]:
    """Copy one pool entry into durable uploads and place it through the normal measured audio-import pipeline.

    The caller owns project persistence and project/media notifications. This helper owns
    best-effort cleanup of newly copied uploads when validation or placement fails.
    """
    start_ticks = int(arrangement_start_ticks)
    if start_ticks < 0:
        raise ValueError("sound pool placement requires a nonnegative arrangement start")
    entry = find_pool_entry(pool_root(data_root, project.id), entry_id)
    source = resolve_pool_audio(pool_root(data_root, project.id), entry_id)
    copied: list[tuple[Path, str]] = []
    try:
        copied = copy_audio_imports_to_uploads([(source, f"{entry.get('name') or 'sound'}.wav")], uploads)
        result = place_imported_audio_file_batch(project, copied, target_track_id or None, start_ticks)
    except Exception:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise
    return {"entry": entry, "copied": copied, "result": result}
