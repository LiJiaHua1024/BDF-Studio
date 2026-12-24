from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .audio_editing import auto_analyze_long_clip_tempo
from .audio_file_imports import delete_audio_source_and_orphaned_decode_cache, probe_audio_file
from .models import AudioClip, Project, Track, TrackType, new_id
from .platform_utils import (
    atomic_write_text,
    exclusive_file_lock,
    read_text_shared,
    sanitize_filename_component,
)
from .project_store import ProjectStore

AUDIO_MEDIA_EXTENSIONS = {".wav", ".flac", ".ogg", ".mp3", ".m4a", ".aac", ".aiff", ".aif", ".ape"}

_MEDIA_LOCKS: dict[Path, threading.RLock] = {}
_MEDIA_LOCKS_GUARD = threading.Lock()


@contextmanager
def media_library_lock(root: Path) -> Iterator[None]:
    """Serialize read-modify-write updates to media metadata and smart collections."""
    resolved = Path(root).resolve()
    with _MEDIA_LOCKS_GUARD:
        lock = _MEDIA_LOCKS.setdefault(resolved, threading.RLock())
    with lock, exclusive_file_lock(resolved / ".media_library.lock"):
        yield


def resolve_media(root: Path, media_name: str) -> Path:
    safe = sanitize_filename_component(media_name, fallback="", preserve_spaces=True)
    if not safe:
        raise KeyError("media file not found")
    path = (root / safe).resolve()
    if (
        path.parent != root.resolve()
        or not path.exists()
        or not path.is_file()
        or path.suffix.lower() not in AUDIO_MEDIA_EXTENSIONS
    ):
        raise KeyError("media file not found")
    return path


def media_metadata_path(root: Path) -> Path:
    return root / "media_metadata.json"


def load_media_metadata(root: Path) -> dict[str, Any]:
    path = media_metadata_path(root)
    if not path.exists():
        return {}
    try:
        raw = json.loads(read_text_shared(path, encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"media metadata file is unreadable or corrupt: {path.name}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"media metadata file is corrupt: expected an object in {path.name}")
    return raw


def save_media_metadata(root: Path, metadata: dict[str, Any]) -> None:
    atomic_write_text(media_metadata_path(root), json.dumps(metadata, ensure_ascii=False, indent=2))


SMART_TEXT_FIELDS = {"name", "file_name"}
SMART_LABEL_FIELDS = {"tag", "folder"}
SMART_NUMERIC_FIELDS = {"duration_seconds", "sample_rate", "channels", "size"}
SMART_FIELDS = SMART_TEXT_FIELDS | SMART_LABEL_FIELDS | SMART_NUMERIC_FIELDS | {"valid"}
SMART_TEXT_OPERATORS = {"contains", "not_contains", "equals"}
SMART_LABEL_OPERATORS = {"includes", "excludes"}
SMART_NUMERIC_OPERATORS = {"eq", "gt", "gte", "lt", "lte"}


def smart_collections_path(root: Path) -> Path:
    return root / "media_smart_collections.json"


def load_smart_collections(root: Path) -> list[dict[str, Any]]:
    path = smart_collections_path(root)
    if not path.exists():
        return []
    try:
        raw = json.loads(read_text_shared(path, encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"media smart collections file is unreadable or corrupt: {path.name}") from exc
    if not isinstance(raw, list):
        raise ValueError(f"media smart collections file is corrupt: expected a list in {path.name}")
    return list(raw)


def save_smart_collections(root: Path, collections: list[dict[str, Any]]) -> None:
    atomic_write_text(smart_collections_path(root), json.dumps(collections, ensure_ascii=False, indent=2))


def validate_smart_collection(payload: dict[str, Any], collection_id: str | None = None) -> dict[str, Any]:
    """Validate a user smart collection without evaluating or copying media."""
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 80:
        raise ValueError("smart collection name is required and must be 80 characters or fewer")
    match = str(payload.get("match") or "all").lower()
    if match not in {"all", "any"}:
        raise ValueError("smart collection match must be all or any")
    raw_rules = payload.get("rules")
    if not isinstance(raw_rules, list) or not 1 <= len(raw_rules) <= 8:
        raise ValueError("smart collection requires 1-8 rules")
    rules: list[dict[str, str]] = []
    for raw in raw_rules:
        if not isinstance(raw, dict):
            raise ValueError("smart collection rules must be objects")
        field = str(raw.get("field") or "")
        operator = str(raw.get("operator") or "")
        value = str(raw.get("value") or "").strip()
        if field not in SMART_FIELDS:
            raise ValueError(f"unsupported smart collection field: {field or '<empty>'}")
        if len(value) > 120:
            raise ValueError("smart collection rule values must be 120 characters or fewer")
        if field in SMART_TEXT_FIELDS and operator not in SMART_TEXT_OPERATORS:
            raise ValueError(f"operator {operator or '<empty>'} is not valid for {field}")
        if field in SMART_LABEL_FIELDS and operator not in SMART_LABEL_OPERATORS:
            raise ValueError(f"operator {operator or '<empty>'} is not valid for {field}")
        if field in SMART_NUMERIC_FIELDS:
            if operator not in SMART_NUMERIC_OPERATORS:
                raise ValueError(f"operator {operator or '<empty>'} is not valid for {field}")
            try:
                number = float(value)
            except ValueError as exc:
                raise ValueError(f"{field} rule value must be numeric") from exc
            if not math.isfinite(number):
                raise ValueError(f"{field} rule value must be finite")
        if field == "valid":
            if operator != "is" or value.lower() not in {"true", "false"}:
                raise ValueError("valid rule must use operator 'is' with value true or false")
        if not value:
            raise ValueError("smart collection rule values cannot be empty")
        rules.append({"field": field, "operator": operator, "value": value})
    now = time.time()
    return {
        "id": collection_id or str(payload.get("id") or new_id("smart")),
        "name": name,
        "match": match,
        "rules": rules,
        "created_at": float(payload.get("created_at") or now),
        "updated_at": now,
    }


def upsert_smart_collection(root: Path, payload: dict[str, Any], collection_id: str | None = None) -> dict[str, Any]:
    with media_library_lock(root):
        collections = load_smart_collections(root)
        existing = next((item for item in collections if item.get("id") == collection_id), None) if collection_id else None
        if collection_id and existing is None:
            raise KeyError("smart collection not found")
        merged = {**(existing or {}), **payload}
        collection = validate_smart_collection(merged, collection_id=collection_id)
        if collection_id:
            collections = [collection if item.get("id") == collection_id else item for item in collections]
        else:
            if len(collections) >= 64:
                raise ValueError("at most 64 smart collections are supported")
            collections.append(collection)
        save_smart_collections(root, collections)
        return collection


def delete_smart_collection(root: Path, collection_id: str) -> dict[str, Any]:
    with media_library_lock(root):
        collections = load_smart_collections(root)
        collection = next((item for item in collections if item.get("id") == collection_id), None)
        if collection is None:
            raise KeyError("smart collection not found")
        save_smart_collections(root, [item for item in collections if item.get("id") != collection_id])
        return collection


def media_matches_smart_rule(item: dict[str, Any], rule: dict[str, Any]) -> bool:
    field = str(rule.get("field") or "")
    operator = str(rule.get("operator") or "")
    value = str(rule.get("value") or "")
    if field in SMART_TEXT_FIELDS:
        actual = str(item.get(field) or "")
        needle = value.casefold()
        haystack = actual.casefold()
        if operator == "contains":
            return needle in haystack
        if operator == "not_contains":
            return needle not in haystack
        return haystack == needle
    if field in SMART_LABEL_FIELDS:
        key = "tags" if field == "tag" else "folders"
        labels = [str(label).casefold() for label in item.get(key) or []]
        present = value.casefold() in labels
        return present if operator == "includes" else not present
    if field == "valid":
        return bool(item.get("valid")) == (value.lower() == "true")
    try:
        actual = float(item.get(field) or 0.0)
        expected = float(value)
    except (TypeError, ValueError):
        return False
    if operator == "eq":
        return actual == expected
    if operator == "gt":
        return actual > expected
    if operator == "gte":
        return actual >= expected
    if operator == "lt":
        return actual < expected
    return actual <= expected


def media_matches_smart_collection(item: dict[str, Any], collection: dict[str, Any]) -> bool:
    rules = list(collection.get("rules") or [])
    if not rules:
        return False
    results = [media_matches_smart_rule(item, rule) for rule in rules]
    return any(results) if collection.get("match") == "any" else all(results)


def filter_media_smart_collection(items: list[dict[str, Any]], collection: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in items if media_matches_smart_collection(item, collection)]


def clean_media_labels(values: list[str] | None, field: str) -> list[str]:
    if values is None:
        return []
    cleaned = []
    for value in values:
        item = str(value).strip()
        if not item:
            continue
        if len(item) > 40:
            raise ValueError(f"media {field} must be at most 40 characters")
        if item not in cleaned:
            cleaned.append(item)
    return cleaned[:24]


def update_media_organization(
    root: Path,
    media_name: str,
    tags: list[str] | None = None,
    folders: list[str] | None = None,
    display_name: str | None = None,
) -> dict[str, Any]:
    """Patch durable media-bin organization metadata while preserving omitted fields."""
    path = resolve_media(root, media_name)
    cleaned_tags = clean_media_labels(tags, "tags") if tags is not None else None
    cleaned_folders = clean_media_labels(folders, "folders") if folders is not None else None
    with media_library_lock(root):
        metadata = load_media_metadata(root)
        current = dict(metadata.get(path.name) or {})
        if cleaned_tags is not None:
            current["tags"] = cleaned_tags
        if cleaned_folders is not None:
            current["folders"] = cleaned_folders
        if display_name is not None:
            display = str(display_name).strip()
            if len(display) > 120:
                raise ValueError("media display name must be 120 characters or fewer")
            if display:
                current["display_name"] = display
            else:
                current.pop("display_name", None)
        if current.get("tags") or current.get("folders") or current.get("display_name"):
            metadata[path.name] = current
        else:
            metadata.pop(path.name, None)
        save_media_metadata(root, metadata)
    return media_entry(path)


def rename_media(root: Path, media_name: str, display_name: str) -> dict[str, Any]:
    """Set or clear a stable media-bin display alias without renaming the source file."""
    path = resolve_media(root, media_name)
    display = str(display_name).strip()
    if len(display) > 120:
        raise ValueError("media display name must be 120 characters or fewer")
    with media_library_lock(root):
        metadata = load_media_metadata(root)
        current = dict(metadata.get(path.name) or {})
        if display:
            current["display_name"] = display
        else:
            current.pop("display_name", None)
        if current:
            metadata[path.name] = current
        else:
            metadata.pop(path.name, None)
        save_media_metadata(root, metadata)
    return media_entry(path)


def media_entry(path: Path) -> dict[str, Any]:
    parts = path.name.split("_", 2)
    entry: dict[str, Any] = {
        "id": path.name,
        "name": parts[2] if len(parts) == 3 else path.name,
        "file_name": path.name,
        "path": str(path),
        "size": path.stat().st_size,
        "modified_at": path.stat().st_mtime,
        "valid": False,
    }
    try:
        info = probe_audio_file(path, decode_exact=False)
        entry.update(valid=True, duration_seconds=float(info["duration_seconds"]), sample_rate=int(info["sample_rate"]), channels=int(info["channels"]))
    except Exception as exc:
        entry["error"] = str(exc)
    organization = load_media_metadata(path.parent).get(path.name) or {}
    entry["tags"] = list(organization.get("tags") or [])
    entry["folders"] = list(organization.get("folders") or [])
    if organization.get("display_name"):
        entry["name"] = str(organization["display_name"])
        entry["display_name"] = entry["name"]
    return entry


def list_media(root: Path) -> list[dict[str, Any]]:
    if not root.exists():
        return []
    return [media_entry(path) for path in sorted(root.iterdir(), key=lambda item: item.stat().st_mtime, reverse=True) if path.is_file() and path.suffix.lower() in AUDIO_MEDIA_EXTENSIONS]


def _clip_referenced_media_paths(clip: Any) -> set[str]:
    paths: set[str] = set()
    clip_path = str(getattr(clip, "path", "") or "").strip()
    if clip_path:
        paths.add(str(Path(clip_path).resolve()))
    warp_source = getattr(clip, "warp_source", None)
    if isinstance(warp_source, dict):
        original_path = str(warp_source.get("path") or "").strip()
        if original_path:
            paths.add(str(Path(original_path).resolve()))
    return paths


def projects_using_media(store: ProjectStore, path: Path) -> list[str]:
    target = str(path.resolve())
    users = []
    unreadable = []
    for summary in store.list():
        if summary.get("corrupt") or summary.get("openable") is False:
            unreadable.append(str(summary.get("id") or "unknown"))
            continue
        try:
            project = store.get(summary["id"])
        except Exception:
            unreadable.append(str(summary.get("id") or "unknown"))
            continue
        video_clip = project.video_track.clip
        video_used = video_clip is not None and target in _clip_referenced_media_paths(video_clip)
        if not video_used and video_clip is not None and video_clip.path:
            raw_video_str = str(video_clip.path).strip()
            raw_video = Path(raw_video_str)
            if raw_video_str.startswith("/uploads/"):
                video_used = str((path.parent / raw_video.name).resolve()) == target
            elif not raw_video.is_absolute():
                video_used = str((path.parent / raw_video).resolve()) == target
        if video_used or any(target in _clip_referenced_media_paths(clip) for track in project.tracks for clip in track.clips):
            users.append(project.id)
    if unreadable:
        shown = ", ".join(unreadable[:3])
        extra = "" if len(unreadable) <= 3 else f" and {len(unreadable) - 3} more"
        raise ValueError(
            f"cannot verify media usage because {len(unreadable)} project file(s) are unreadable ({shown}{extra}); "
            "repair or explicitly delete the unreadable project before deleting media"
        )
    return users


def place_media_clip(store: ProjectStore, project: Project, root: Path, media_name: str, start_ticks: int = 0, track_id: str | None = None):
    path = resolve_media(root, media_name)
    info = probe_audio_file(path)
    if track_id:
        track = project.track(track_id)
        if track.type not in {TrackType.AUDIO, TrackType.ACCOMPANIMENT}:
            raise ValueError("imported audio clips can only be placed on audio/accompaniment tracks")
    else:
        track = project.add_track(Track(name=f"Audio — {Path(media_entry(path)['name']).stem}", type=TrackType.AUDIO, color="#ff8f5a"))
    duration_ticks = project.seconds_to_ticks_from(max(0, int(start_ticks)), float(info["duration_seconds"]))
    clip = AudioClip(path=str(path), start_ticks=max(0, int(start_ticks)), duration_ticks=duration_ticks, label=Path(media_entry(path)["name"]).stem)
    auto_analyze_long_clip_tempo(project, clip)
    track.clips.append(clip)
    track.clips.sort(key=lambda item: item.start_ticks)
    store.save(project)
    return track, clip


def delete_media_file(store: ProjectStore, root: Path, media_name: str) -> dict[str, Any]:
    path = resolve_media(root, media_name)
    users = projects_using_media(store, path)
    if users:
        raise ValueError(f"media file is used by arrangement clips in {len(users)} project(s); remove those clips before deleting it")
    entry = media_entry(path)
    delete_audio_source_and_orphaned_decode_cache(path, root, root.parent / "decoded_audio")
    with media_library_lock(root):
        metadata = load_media_metadata(root)
        if metadata.pop(path.name, None) is not None:
            save_media_metadata(root, metadata)
    return entry
