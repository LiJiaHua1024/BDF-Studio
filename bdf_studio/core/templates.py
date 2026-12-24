"""Durable local user-defined song-template library.

This is a local-only template library stored on disk.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import zipfile
import zlib
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any

from bdf_studio.core.freeze import freeze_source_hash, validate_frozen_tracks
from bdf_studio.core.models import Project, new_id
from bdf_studio.core.platform_utils import (
    _WINDOWS_RESERVED_NAMES,
    atomic_replace,
    exclusive_file_lock,
    is_absolute_filesystem_path,
    read_text_shared,
    sanitize_filename_component,
)
from bdf_studio.core.project_store import ProjectStore, normalize_project_tags

TEMPLATE_SCHEMA_VERSION = 2
TEMPLATE_READABLE_SCHEMA_VERSIONS = {1, 2}
TEMPLATE_PACKAGE_SCHEMA_VERSION = 1
TEMPLATE_PACKAGE_FORMAT = "bdf-studio-template"
TEMPLATE_PACKAGE_SUFFIX = ".bdf-template.zip"
TEMPLATE_ASSET_URI_PREFIX = "bdf-template-asset://"
MAX_TEMPLATE_PACKAGE_MEMBERS = 520
MAX_TEMPLATE_PACKAGE_ASSETS = 512
MAX_TEMPLATE_PACKAGE_UNCOMPRESSED_BYTES = 3 * 1024**3
MAX_TEMPLATE_METADATA_BYTES = 4 * 1024**2
MAX_TEMPLATE_PROJECT_BYTES = 64 * 1024**2
MAX_TEMPLATE_VOICE_REFERENCES = 64
_ALLOWED_TEMPLATE_MEDIA_SUFFIXES = frozenset({
    ".wav", ".flac", ".ogg", ".mp3", ".m4a", ".aac", ".aiff", ".aif", ".ape",
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v",
})


def _clean_text(value: str, label: str, maximum: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > maximum:
        raise ValueError(f"template {label} must be at most {maximum} characters")
    return text


def _safe_filename(value: str) -> str:
    return sanitize_filename_component(value, fallback="asset.bin", max_length=96)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


_METADATA_LABEL_KEYS = frozenset({"name", "description", "source_project_title", "tags"})
_VOICE_REF_LABEL_KEYS = frozenset({"name", "origin", "native_language", "license_label", "tags"})
_VOICE_USE_LABEL_KEYS = frozenset({"track_name"})


def _walk_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _walk_strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_strings(item)


def _walk_template_metadata_nonlabel_strings(metadata: dict[str, Any]) -> Iterable[str]:
    """Yield metadata strings excluding descriptive labels that may legitimately start with '/'."""
    for key, value in metadata.items():
        if key in _METADATA_LABEL_KEYS:
            continue
        if key == "voice_references" and isinstance(value, list):
            for voice in value:
                if not isinstance(voice, dict):
                    yield from _walk_strings(voice)
                    continue
                for vkey, vval in voice.items():
                    if vkey in _VOICE_REF_LABEL_KEYS:
                        continue
                    if vkey == "uses" and isinstance(vval, list):
                        for use in vval:
                            if not isinstance(use, dict):
                                yield from _walk_strings(use)
                                continue
                            for ukey, uval in use.items():
                                if ukey not in _VOICE_USE_LABEL_KEYS:
                                    yield from _walk_strings(uval)
                    else:
                        yield from _walk_strings(vval)
        else:
            yield from _walk_strings(value)


def _rewrite_strings(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_rewrite_strings(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: _rewrite_strings(item, mapping) for key, item in value.items()}
    return value


def _redact_absolute_strings(value: Any) -> Any:
    if isinstance(value, str):
        return "" if is_absolute_filesystem_path(value) else value
    if isinstance(value, list):
        return [_redact_absolute_strings(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_absolute_strings(item) for key, item in value.items()}
    return value


def _redact_project_template_paths(payload: dict[str, Any]) -> dict[str, Any]:
    """Redact only unmapped media/metadata paths, keeping labels and plugin metadata intact."""
    if isinstance(payload.get("metadata"), dict):
        payload["metadata"] = _redact_absolute_strings(payload["metadata"])
    if "render_job_awareness" in payload and payload["render_job_awareness"] is not None:
        payload["render_job_awareness"] = _redact_absolute_strings(payload["render_job_awareness"])

    video_track = payload.get("video_track")
    if isinstance(video_track, dict) and isinstance(video_track.get("clip"), dict):
        clip = video_track["clip"]
        if isinstance(clip.get("path"), str) and is_absolute_filesystem_path(clip["path"]):
            clip["path"] = ""

    for track in payload.get("tracks") or []:
        if not isinstance(track, dict):
            continue
        for field in ("reference_voice_path", "render_path"):
            if isinstance(track.get(field), str) and is_absolute_filesystem_path(track[field]):
                track[field] = ""
        for voice in track.get("unison_voices") or []:
            if isinstance(voice, dict) and isinstance(voice.get("reference_voice_path"), str):
                if is_absolute_filesystem_path(voice["reference_voice_path"]):
                    voice["reference_voice_path"] = ""
        for clip in track.get("clips") or []:
            if not isinstance(clip, dict):
                continue
            if isinstance(clip.get("path"), str) and is_absolute_filesystem_path(clip["path"]):
                clip["path"] = ""
            warp_source = clip.get("warp_source")
            if isinstance(warp_source, dict) and isinstance(warp_source.get("path"), str):
                if is_absolute_filesystem_path(warp_source["path"]):
                    warp_source["path"] = ""
        for clip in track.get("vocal_clips") or []:
            if isinstance(clip, dict) and isinstance(clip.get("render_path"), str):
                if is_absolute_filesystem_path(clip["render_path"]):
                    clip["render_path"] = ""
        frozen = track.get("frozen")
        if isinstance(frozen, dict) and isinstance(frozen.get("audio_path"), str):
            if is_absolute_filesystem_path(frozen["audio_path"]):
                frozen["audio_path"] = ""
    return payload


def _asset_uri(asset_name: str) -> str:
    return TEMPLATE_ASSET_URI_PREFIX + asset_name


def _asset_name_from_uri(value: Any) -> str | None:
    if not isinstance(value, str) or not value.startswith(TEMPLATE_ASSET_URI_PREFIX):
        return None
    asset_name = value[len(TEMPLATE_ASSET_URI_PREFIX):]
    if not asset_name or "/" in asset_name or "\\" in asset_name or Path(asset_name).name != asset_name:
        return None
    return asset_name


def _valid_asset_name(value: Any) -> bool:
    if not isinstance(value, str) or not value or value in {".", ".."}:
        return False
    return value == sanitize_filename_component(value, fallback="__invalid_asset__", preserve_spaces=True, max_length=160)


def _valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _profile_value(profile: Any, key: str, default: Any = None) -> Any:
    if isinstance(profile, dict):
        return profile.get(key, default)
    return getattr(profile, key, default)


def _voice_reference_uses(project: Project) -> list[dict[str, Any]]:
    uses: list[dict[str, Any]] = []
    for track in project.tracks:
        if track.reference_voice_path or str(track.voice_id or "") not in {"", "zero-shot-reference"}:
            uses.append({
                "voice_id": str(track.voice_id or ""),
                "reference_voice_path": track.reference_voice_path,
                "use": {"track_id": track.id, "track_name": track.name, "role": "track"},
            })
        for voice in track.unison_voices:
            if voice.reference_voice_path or str(voice.voice_id or "") not in {"", "zero-shot-reference"}:
                uses.append({
                    "voice_id": str(voice.voice_id or ""),
                    "reference_voice_path": voice.reference_voice_path,
                    "use": {"track_id": track.id, "track_name": track.name, "role": "unison", "unison_voice_id": voice.id},
                })
    return uses


def _voice_reference_manifest(
    project: Project,
    asset_entries: list[dict[str, Any]],
    asset_name_by_path: dict[str, str],
    voice_profiles: Iterable[Any] | None,
) -> list[dict[str, Any]]:
    profiles = {}
    for profile in voice_profiles or []:
        voice_id = str(_profile_value(profile, "id", "") or "")
        if voice_id:
            profiles[voice_id] = profile

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    asset_info = {str(item.get("asset")): item for item in asset_entries}
    for item in _voice_reference_uses(project):
        reference = str(item.get("reference_voice_path") or "")
        voice_id = _clean_text(str(item.get("voice_id") or "external-reference"), "voice id", 120) or "external-reference"
        key = (voice_id, reference)
        entry = grouped.get(key)
        if entry is None:
            profile = profiles.get(voice_id)
            asset_name = asset_name_by_path.get(reference)
            if reference and asset_name is None:
                try:
                    asset_name = asset_name_by_path.get(str(Path(reference).resolve()))
                except OSError:
                    asset_name = None
            asset = asset_info.get(asset_name or "")
            fallback_name = Path(reference).stem if reference else voice_id
            entry = {
                "voice_id": voice_id,
                "name": _clean_text(str(_profile_value(profile, "name", fallback_name) or fallback_name), "voice name", 120),
                "origin": _clean_text(str(_profile_value(profile, "origin", "external") or "external"), "voice origin", 80),
                "native_language": _clean_text(str(_profile_value(profile, "native_language", "") or ""), "voice language", 24) or None,
                "license_label": _clean_text(str(_profile_value(profile, "license_label", "") or ""), "voice license", 240) or None,
                "tags": normalize_project_tags(list(_profile_value(profile, "tags", []) or [])),
                "reference_file": _clean_text(Path(reference).name if reference else "", "voice reference file", 160) or None,
                "reference_asset": asset_name,
                "reference_sha256": asset.get("sha256") if asset else None,
                "profile_found_in_source_library": profile is not None,
                "uses": [],
            }
            grouped[key] = entry
        if len(entry["uses"]) < 16:
            use = dict(item["use"])
            use["track_name"] = _clean_text(str(use.get("track_name") or ""), "track name", 120)
            entry["uses"].append(use)

    entries = sorted(grouped.values(), key=lambda item: (str(item.get("voice_id")), str(item.get("reference_file") or "")))
    if len(entries) > MAX_TEMPLATE_VOICE_REFERENCES:
        raise ValueError(f"template supports at most {MAX_TEMPLATE_VOICE_REFERENCES} custom voice references")
    return entries


def _validated_package_project_payload(payload: dict[str, Any], asset_names: set[str]) -> Project:
    try:
        project = Project.model_validate(payload)
    except Exception as exc:
        raise ValueError("template project payload is invalid") from exc
    for raw in _walk_strings(payload):
        if isinstance(raw, str) and raw.startswith(TEMPLATE_ASSET_URI_PREFIX):
            asset_name = _asset_name_from_uri(raw)
            if asset_name is None or asset_name not in asset_names:
                raise ValueError("template project references an unknown packaged asset")
    for raw in _walk_strings({"metadata": payload.get("metadata"), "render_job_awareness": payload.get("render_job_awareness")}):
        if is_absolute_filesystem_path(raw):
            raise ValueError("template project contains a non-portable absolute path")
    media_paths = list(_required_project_media_paths(project))
    for track in project.tracks:
        if track.frozen is not None and track.frozen.audio_path:
            media_paths.append(track.frozen.audio_path)
    for path in media_paths:
        asset_name = _asset_name_from_uri(path)
        if asset_name is None or asset_name not in asset_names:
            raise ValueError("template project contains an external playback-critical media reference")
    return project


def _validate_template_metadata_document(metadata: Any, *, package: bool = False) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        raise ValueError("template metadata must be a JSON object")
    version = metadata.get("schema_version")
    if package:
        if version != TEMPLATE_SCHEMA_VERSION:
            raise ValueError(f"template package schema version must be {TEMPLATE_SCHEMA_VERSION}")
    elif version not in TEMPLATE_READABLE_SCHEMA_VERSIONS:
        raise ValueError(f"unsupported template schema version: {version}")
    name = _clean_text(str(metadata.get("name") or ""), "name", 80)
    if not name:
        raise ValueError("template name must be non-empty")
    _clean_text(str(metadata.get("description") or ""), "description", 500)
    normalize_project_tags(list(metadata.get("tags") or []))
    assets = metadata.get("assets")
    if not isinstance(assets, list) or len(assets) > MAX_TEMPLATE_PACKAGE_ASSETS:
        raise ValueError("template metadata contains an invalid asset list")
    seen: set[str] = set()
    total_bytes = 0
    for item in assets:
        if not isinstance(item, dict) or not _valid_asset_name(item.get("asset")):
            raise ValueError("template metadata contains an unsafe asset path")
        asset_name = str(item["asset"])
        if asset_name in seen:
            raise ValueError("template metadata contains duplicate assets")
        seen.add(asset_name)
        if not _valid_sha256(item.get("sha256")):
            raise ValueError("template metadata contains an invalid asset hash")
        try:
            size = int(item.get("bytes", -1))
        except (TypeError, ValueError) as exc:
            raise ValueError("template metadata contains an invalid asset size") from exc
        if size < 0 or size > MAX_TEMPLATE_PACKAGE_UNCOMPRESSED_BYTES:
            raise ValueError("template metadata contains an invalid asset size")
        total_bytes += size
    if int(metadata.get("asset_count", len(assets)) or 0) != len(assets) or int(metadata.get("asset_bytes", total_bytes) or 0) != total_bytes:
        raise ValueError("template asset count/byte metadata is inconsistent")
    voices = metadata.get("voice_references", [])
    if not isinstance(voices, list) or len(voices) > MAX_TEMPLATE_VOICE_REFERENCES:
        raise ValueError("template metadata contains an invalid voice reference list")
    for voice in voices:
        if not isinstance(voice, dict):
            raise ValueError("template voice references must be objects")
        _clean_text(str(voice.get("voice_id") or ""), "voice id", 120)
        _clean_text(str(voice.get("name") or ""), "voice name", 120)
        _clean_text(str(voice.get("origin") or ""), "voice origin", 80)
        _clean_text(str(voice.get("native_language") or ""), "voice language", 24)
        _clean_text(str(voice.get("license_label") or ""), "voice license", 240)
        _clean_text(str(voice.get("reference_file") or ""), "voice reference file", 160)
        tags = voice.get("tags", [])
        if not isinstance(tags, list) or len(tags) > 24:
            raise ValueError("template voice reference tags are invalid")
        normalize_project_tags(tags)
        if voice.get("reference_asset") is not None and str(voice.get("reference_asset")) not in seen:
            raise ValueError("template voice reference points at an unknown asset")
        if voice.get("reference_sha256") is not None and not _valid_sha256(voice.get("reference_sha256")):
            raise ValueError("template voice reference contains an invalid asset hash")
        uses = voice.get("uses", [])
        if not isinstance(uses, list) or len(uses) > 16:
            raise ValueError("template voice reference uses must be a bounded list")
        for use in uses:
            if not isinstance(use, dict):
                raise ValueError("template voice reference uses must be objects")
            _clean_text(str(use.get("track_id") or ""), "voice use track id", 120)
            _clean_text(str(use.get("track_name") or ""), "voice use track name", 120)
            _clean_text(str(use.get("role") or ""), "voice use role", 40)
    return metadata


def _validate_template_package_filename(path: Path) -> None:
    if not path.name.lower().endswith(TEMPLATE_PACKAGE_SUFFIX):
        raise ValueError(f"template package filename must end with {TEMPLATE_PACKAGE_SUFFIX}")


def _zip_member_parts(name: str, *, allow_dir: bool = False) -> tuple[str, ...]:
    if not name or "\\" in name:
        raise ValueError(f"unsafe template package path: {name}")
    clean = name[:-1] if (allow_dir and name.endswith("/")) else name
    if not clean:
        raise ValueError(f"unsafe template package path: {name}")
    posix = PurePosixPath(clean)
    if posix.is_absolute() or ".." in posix.parts or posix.as_posix() != clean or (posix.parts and ":" in posix.parts[0]):
        raise ValueError(f"unsafe template package path: {name}")
    return posix.parts


def _copy_zip_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, target: Path) -> None:
    written = 0
    with archive.open(member) as source, target.open("wb") as destination:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > member.file_size:
                raise ValueError(f"template package member exceeds its declared size: {member.filename}")
            destination.write(chunk)
    if written != member.file_size or target.stat().st_size != member.file_size:
        raise ValueError(f"template package member is truncated or corrupt: {member.filename}")


def _refresh_frozen_track_source_hashes(project: Project) -> None:
    """Re-anchor generated freeze-cache locations after lossless template asset relocation."""
    for track in project.tracks:
        if track.frozen is not None:
            track.frozen.source_hash = freeze_source_hash(track)


def _required_project_media_paths(project: Project) -> list[str]:
    paths: list[str] = []
    if project.video_track.clip is not None:
        paths.append(project.video_track.clip.path)
    for track in project.tracks:
        if track.reference_voice_path:
            paths.append(track.reference_voice_path)
        if track.render_path:
            paths.append(track.render_path)
        for voice in track.unison_voices:
            if voice.reference_voice_path:
                paths.append(voice.reference_voice_path)
        for clip in track.clips:
            paths.append(clip.path)
            snapshot = clip.warp_source or {}
            source_path = snapshot.get("path") if isinstance(snapshot, dict) else None
            if source_path:
                paths.append(str(source_path))
        for clip in track.vocal_clips:
            if clip.render_path:
                paths.append(clip.render_path)
    return [path for path in dict.fromkeys(paths) if path]


class LocalTemplateLibrary:
    """Save and instantiate independent local project templates."""

    def __init__(self, root: Path, instances_root: Path, projects_root: Path | None = None):
        self.root = Path(root)
        self.instances_root = Path(instances_root)
        self.projects_root = Path(projects_root) if projects_root is not None else None
        self.root.mkdir(parents=True, exist_ok=True)
        self.instances_root.mkdir(parents=True, exist_ok=True)
        self.cleanup_stale_staging_dirs(max_age_seconds=3600.0)

    def cleanup_stale_staging_dirs(self, *, max_age_seconds: float = 0.0) -> int:
        """Remove orphaned ``.tmp-*`` and ``.import-*`` staging directories left by crashes."""
        removed = 0
        now = time.time()
        try:
            entries = list(self.root.iterdir())
        except OSError:
            return 0
        for entry in entries:
            name = entry.name
            if not (name.startswith(".tmp-") or name.startswith(".import-")):
                continue
            if entry.is_symlink() or not entry.is_dir():
                continue
            if max_age_seconds > 0.0:
                try:
                    if now - entry.stat().st_mtime < max_age_seconds:
                        continue
                except OSError:
                    continue
            shutil.rmtree(entry, ignore_errors=True)
            if not entry.exists():
                removed += 1
        return removed

    def _template_dir(self, template_id: str) -> Path:
        safe = "".join(ch for ch in template_id if ch.isalnum() or ch in {"_", "-"})
        if safe != template_id or not safe:
            raise KeyError(f"template not found: {template_id}")
        return self.root / safe

    def _metadata_path(self, template_id: str) -> Path:
        return self._template_dir(template_id) / "template.json"

    def _project_path(self, template_id: str) -> Path:
        return self._template_dir(template_id) / "project.bdfproj"

    def _metadata(self, template_id: str) -> dict[str, Any]:
        path = self._metadata_path(template_id)
        if not path.exists():
            raise KeyError(f"template not found: {template_id}")
        try:
            metadata = json.loads(read_text_shared(path, encoding="utf-8"))
        except Exception as exc:
            raise ValueError(f"template metadata is unreadable: {template_id}") from exc
        version = metadata.get("schema_version")
        if version not in TEMPLATE_READABLE_SCHEMA_VERSIONS:
            raise ValueError(f"unsupported template schema version: {version}")
        return metadata

    def get_template(self, template_id: str) -> dict[str, Any]:
        metadata = dict(self._metadata(template_id))
        metadata["id"] = template_id
        return metadata

    def list_templates(self, query: str = "") -> list[dict[str, Any]]:
        templates: list[dict[str, Any]] = []
        for directory in sorted(self.root.iterdir(), key=lambda item: item.name):
            if not directory.is_dir() or directory.name.startswith("."):
                continue
            try:
                metadata = self._metadata(directory.name)
            except Exception:
                continue
            metadata = dict(metadata)
            metadata.pop("assets", None)
            metadata["id"] = directory.name
            templates.append(metadata)
        needle = " ".join((query or "").lower().split())
        if needle:
            templates = [
                item for item in templates
                if needle in str(item.get("name", "")).lower()
                or needle in str(item.get("description", "")).lower()
                or any(needle in str(tag).lower() for tag in item.get("tags", []))
            ]
        templates.sort(key=lambda item: (-(float(item.get("updated_at") or 0)), str(item.get("name", "")).lower()))
        return templates

    def save_template(
        self,
        project: Project,
        name: str,
        description: str = "",
        tags: list[str] | None = None,
        voice_profiles: Iterable[Any] | None = None,
        allowed_media_roots: Iterable[Path] | None = None,
    ) -> dict[str, Any]:
        template_name = _clean_text(name, "name", 80)
        if not template_name:
            raise ValueError("template name must be non-empty")
        template_description = _clean_text(description, "description", 500)
        template_tags = normalize_project_tags(tags or [])
        validate_frozen_tracks(project)
        required = _required_project_media_paths(project)
        relative = [path for path in required if not Path(path).is_absolute()]
        if relative:
            raise ValueError("template media references must be absolute durable file paths: " + ", ".join(relative[:4]))
        missing = [path for path in required if not Path(path).is_file()]
        if missing:
            raise ValueError("template cannot be saved because required project media is missing: " + ", ".join(missing[:4]))
        resolved_roots = [Path(root).expanduser().resolve() for root in allowed_media_roots] if allowed_media_roots is not None else None
        for raw_path in required:
            candidate = Path(raw_path)
            if candidate.is_symlink():
                raise ValueError(f"template media reference must not be a symbolic link: {candidate.name}")
            if candidate.suffix.lower() not in _ALLOWED_TEMPLATE_MEDIA_SUFFIXES:
                raise ValueError(f"template media reference must be a supported audio or video file: {candidate.name}")
            if resolved_roots is not None:
                resolved = candidate.resolve()
                if not any(resolved.is_relative_to(root) for root in resolved_roots):
                    raise ValueError(f"template media reference is outside managed workspace directories: {candidate.name}")

        template_id = new_id("template")
        temporary = self.root / f".tmp-{template_id}"
        final = self.root / template_id
        assets_dir = temporary / "assets"
        assets_dir.mkdir(parents=True, exist_ok=False)
        try:
            payload = project.model_dump(mode="json")
            source_paths: list[str] = []
            for raw in required:
                try:
                    source_paths.append(str(Path(raw).resolve()))
                except OSError:
                    continue
            source_paths = list(dict.fromkeys(source_paths))
            entries: list[dict[str, Any]] = []
            source_by_asset: dict[str, str] = {}
            asset_name_by_path: dict[str, str] = {}
            mapping: dict[str, str] = {}
            for index, source_text in enumerate(source_paths):
                source = Path(source_text)
                asset_name = f"{index:03d}-{_sha256(source)[:12]}-{_safe_filename(source.name)}"
                destination = assets_dir / asset_name
                shutil.copy2(source, destination)
                entries.append({
                    "asset": asset_name,
                    "sha256": _sha256(destination),
                    "bytes": destination.stat().st_size,
                })
                source_by_asset[asset_name] = source_text
                asset_name_by_path[source_text] = asset_name
            # Map both resolved and exact serialized spellings after copying. Exact
            # serialized strings are the ones that matter for project references.
            # Unlike schema v1, the stored payload uses portable asset URIs rather
            # than this machine's template-library absolute path.
            for asset_name, source_text in source_by_asset.items():
                mapping[source_text] = _asset_uri(asset_name)
            for raw in required:
                try:
                    resolved = str(Path(raw).resolve())
                except OSError:
                    continue
                if resolved in mapping:
                    mapping[raw] = mapping[resolved]
                    asset_name_by_path[raw] = asset_name_by_path[resolved]
            payload = _redact_project_template_paths(_rewrite_strings(payload, mapping))
            template_project = Project.model_validate(payload)
            _refresh_frozen_track_source_hashes(template_project)
            template_project.save(temporary / "project.bdfproj")
            now = time.time()
            metadata = {
                "schema_version": TEMPLATE_SCHEMA_VERSION,
                "id": template_id,
                "name": template_name,
                "description": template_description,
                "tags": template_tags,
                "source_project_id": project.id,
                "source_project_title": project.title,
                "track_count": len(project.tracks),
                "asset_count": len(entries),
                "asset_bytes": sum(int(item["bytes"]) for item in entries),
                "assets": entries,
                "voice_references": _voice_reference_manifest(project, entries, asset_name_by_path, voice_profiles),
                "created_at": now,
                "updated_at": now,
                "local_only": True,
            }
            (temporary / "template.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            atomic_replace(temporary, final)
            return dict(metadata)
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise

    def _verified_assets(self, template_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        metadata = self._metadata(template_id)
        assets = list(metadata.get("assets") or [])
        directory = self._template_dir(template_id)
        for item in assets:
            asset_name = str(item.get("asset", ""))
            if not asset_name or "/" in asset_name or "\\" in asset_name or Path(asset_name).name != asset_name:
                raise ValueError("template metadata contains an unsafe asset path")
            asset = directory / "assets" / asset_name
            if not asset.is_file():
                raise ValueError(f"template asset is missing: {item.get('asset')}")
            if _sha256(asset) != item.get("sha256"):
                raise ValueError(f"template asset failed integrity validation: {item.get('asset')}")
        return metadata, assets

    def instantiate(self, template_id: str, store: ProjectStore, title: str | None = None) -> Project:
        metadata, assets = self._verified_assets(template_id)
        template_project_path = self._project_path(template_id)
        if not template_project_path.exists():
            raise ValueError("template project payload is missing")
        template_project = Project.load(template_project_path)
        validate_frozen_tracks(template_project)
        project = Project.model_validate(template_project.model_dump(mode="json"))
        project.id = new_id("project")
        project.title = _clean_text(title or str(metadata.get("name") or "Template project"), "project title", 120) or "Template project"
        project.metadata = dict(project.metadata or {})
        project.metadata["pinned"] = False
        project.metadata["template_instance_of"] = template_id
        project.metadata["template_name"] = metadata.get("name", "")
        project.created_at = time.time()
        project.render_job_awareness = {}

        instance_assets = self.instances_root / project.id / "assets"
        instance_assets.mkdir(parents=True, exist_ok=False)
        try:
            mapping: dict[str, str] = {}
            payload = project.model_dump(mode="json")
            valid_asset_names = {str(item["asset"]) for item in assets}
            for raw in _walk_strings(payload):
                if isinstance(raw, str) and raw.startswith(TEMPLATE_ASSET_URI_PREFIX):
                    asset_name = _asset_name_from_uri(raw)
                    if asset_name is None or asset_name not in valid_asset_names:
                        raise ValueError("template project payload references an unknown asset")
            for item in assets:
                source = self._template_dir(template_id) / "assets" / item["asset"]
                destination = instance_assets / item["asset"]
                shutil.copy2(source, destination)
                if _sha256(destination) != item["sha256"]:
                    raise ValueError(f"instantiated template asset failed integrity validation: {item['asset']}")
                mapping[str(source)] = str(destination)
                mapping[str(source.resolve())] = str(destination)
                mapping[_asset_uri(str(item["asset"]))] = str(destination)
            payload = _rewrite_strings(payload, mapping)
            project = Project.model_validate(payload)
            _refresh_frozen_track_source_hashes(project)
            project.id = project.id
            project.touch()
            store.save(project)
            return project
        except Exception:
            shutil.rmtree(self.instances_root / project.id, ignore_errors=True)
            raise

    def _portable_template_documents(self, template_id: str) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
        metadata, assets = self._verified_assets(template_id)
        template_project_path = self._project_path(template_id)
        if not template_project_path.exists():
            raise ValueError("template project payload is missing")
        template_project = Project.load(template_project_path)
        directory = self._template_dir(template_id)
        mapping: dict[str, str] = {}
        for item in assets:
            asset_name = str(item["asset"])
            source = directory / "assets" / asset_name
            uri = _asset_uri(asset_name)
            mapping[str(source)] = uri
            mapping[str(source.resolve())] = uri
        payload = _rewrite_strings(template_project.model_dump(mode="json"), mapping)
        asset_names = {str(item["asset"]) for item in assets}
        project = _validated_package_project_payload(payload, asset_names)

        normalized_assets = [
            {"asset": str(item["asset"]), "sha256": str(item["sha256"]), "bytes": int(item["bytes"])}
            for item in assets
        ]
        normalized_metadata = dict(metadata)
        normalized_metadata.update({
            "schema_version": TEMPLATE_SCHEMA_VERSION,
            "track_count": len(project.tracks),
            "asset_count": len(normalized_assets),
            "asset_bytes": sum(int(item["bytes"]) for item in normalized_assets),
            "assets": normalized_assets,
            "voice_references": list(metadata.get("voice_references") or []),
            "local_only": True,
        })
        _validate_template_metadata_document(normalized_metadata, package=True)
        return normalized_metadata, payload, normalized_assets

    def export_template(self, template_id: str, target_path: Path) -> dict[str, Any]:
        """Write a portable, privacy-safe `.bdf-template.zip` package."""
        metadata, payload, assets = self._portable_template_documents(template_id)
        target = Path(target_path)
        _validate_template_package_filename(target)
        parent = target.parent
        if not parent.is_dir():
            raise ValueError(f"template export parent directory does not exist: {parent}")
        if target.exists() and not target.is_file():
            raise ValueError(f"template export target is not a regular file: {target}")

        temporary = target.with_name(f".{target.name}.{new_id('tmp')}.part")
        try:
            manifest = {
                "format": TEMPLATE_PACKAGE_FORMAT,
                "package_schema_version": TEMPLATE_PACKAGE_SCHEMA_VERSION,
                "template_schema_version": TEMPLATE_SCHEMA_VERSION,
                "template_id": str(metadata.get("id") or template_id),
                "name": metadata.get("name"),
                "asset_count": len(assets),
                "asset_bytes": sum(int(item["bytes"]) for item in assets),
                "voice_reference_count": len(metadata.get("voice_references") or []),
                "exported_at": time.time(),
            }
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
                archive.writestr("bdf-template.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                archive.writestr("template.json", json.dumps(metadata, ensure_ascii=False, indent=2))
                archive.writestr("project.bdfproj", json.dumps(payload, ensure_ascii=False, indent=2))
                directory = self._template_dir(template_id)
                for item in assets:
                    asset_name = str(item["asset"])
                    archive.write(directory / "assets" / asset_name, f"assets/{asset_name}")
            atomic_replace(temporary, target)
            return {
                "path": str(target),
                "file_name": target.name,
                "bytes": target.stat().st_size,
                "sha256": _sha256(target),
            }
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def import_template(self, source_path: Path) -> dict[str, Any]:
        """Validate and atomically install a `.bdf-template.zip` package."""
        source = Path(source_path)
        _validate_template_package_filename(source)
        if not source.is_file():
            raise ValueError(f"template package is not a readable file: {source}")
        if source.stat().st_size > MAX_TEMPLATE_PACKAGE_UNCOMPRESSED_BYTES:
            raise ValueError("template package compressed file is too large")

        staging = self.root / f".import-{new_id('template')}"
        (staging / "assets").mkdir(parents=True, exist_ok=False)
        required_names = {"bdf-template.json", "template.json", "project.bdfproj"}
        try:
            try:
                archive_context = zipfile.ZipFile(source)
            except zipfile.BadZipFile as exc:
                raise ValueError("template package is not a readable zip archive") from exc
            with archive_context as archive:
                infos = archive.infolist()
                if len(infos) > MAX_TEMPLATE_PACKAGE_MEMBERS:
                    raise ValueError("template package contains too many members")
                file_infos: list[zipfile.ZipInfo] = []
                seen_names: set[str] = set()
                total_uncompressed = 0
                for member in infos:
                    parts = _zip_member_parts(member.filename, allow_dir=member.is_dir())
                    if member.is_dir():
                        if parts != ("assets",):
                            raise ValueError(f"unexpected template package directory: {member.filename}")
                        continue
                    is_document = len(parts) == 1 and parts[0] in required_names
                    is_asset = len(parts) == 2 and parts[0] == "assets" and _valid_asset_name(parts[1])
                    if not is_document and not is_asset:
                        raise ValueError(f"unexpected template package member: {member.filename}")
                    key = member.filename.lower()
                    if key in seen_names:
                        raise ValueError("template package contains duplicate member names")
                    seen_names.add(key)
                    mode = (member.external_attr >> 16) & 0o170000
                    if mode not in {0, 0o100000}:
                        raise ValueError(f"unsafe template package member type: {member.filename}")
                    if parts[0] == "bdf-template.json" and member.file_size > 1024 * 1024:
                        raise ValueError("template package manifest is too large")
                    if parts[0] == "template.json" and member.file_size > MAX_TEMPLATE_METADATA_BYTES:
                        raise ValueError("template package metadata is too large")
                    if parts[0] == "project.bdfproj" and member.file_size > MAX_TEMPLATE_PROJECT_BYTES:
                        raise ValueError("template package project payload is too large")
                    total_uncompressed += int(member.file_size)
                    if total_uncompressed > MAX_TEMPLATE_PACKAGE_UNCOMPRESSED_BYTES:
                        raise ValueError("template package uncompressed content is too large")
                    file_infos.append(member)

                names = {member.filename for member in file_infos}
                missing = sorted(required_names - names)
                if missing:
                    raise ValueError("template package is missing required files: " + ", ".join(missing))

                staging_root = staging.resolve()
                for member in file_infos:
                    parts = _zip_member_parts(member.filename)
                    target = (staging / Path(*parts)).resolve()
                    if not target.is_relative_to(staging_root):
                        raise ValueError(f"unsafe template package path: {member.filename}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _copy_zip_member(archive, member, target)

            try:
                manifest = json.loads(read_text_shared(staging / "bdf-template.json", encoding="utf-8"))
                metadata = json.loads(read_text_shared(staging / "template.json", encoding="utf-8"))
                payload = json.loads(read_text_shared(staging / "project.bdfproj", encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError("template package contains invalid JSON") from exc
            if not isinstance(manifest, dict) or manifest.get("format") != TEMPLATE_PACKAGE_FORMAT:
                raise ValueError("template package manifest format is invalid")
            if manifest.get("package_schema_version") != TEMPLATE_PACKAGE_SCHEMA_VERSION:
                raise ValueError(f"unsupported template package schema version: {manifest.get('package_schema_version')}")
            if manifest.get("template_schema_version") != TEMPLATE_SCHEMA_VERSION:
                raise ValueError(f"template package requires template schema {TEMPLATE_SCHEMA_VERSION}")
            _validate_template_metadata_document(metadata, package=True)
            if manifest.get("template_id") != str(metadata.get("id") or "") or manifest.get("name") != metadata.get("name"):
                raise ValueError("template package manifest identity is inconsistent")
            assets_for_counts = list(metadata.get("assets") or [])
            if (
                int(manifest.get("asset_count", len(assets_for_counts)) or 0) != len(assets_for_counts)
                or int(manifest.get("asset_bytes", sum(int(item["bytes"]) for item in assets_for_counts)) or 0) != sum(int(item["bytes"]) for item in assets_for_counts)
                or int(manifest.get("voice_reference_count", len(metadata.get("voice_references") or [])) or 0) != len(metadata.get("voice_references") or [])
            ):
                raise ValueError("template package manifest counts are inconsistent")
            original_id = str(metadata.get("id") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", original_id) or original_id.upper() in _WINDOWS_RESERVED_NAMES:
                raise ValueError("template metadata contains an unsafe template id")
            assets = list(metadata.get("assets") or [])
            asset_names = {str(item["asset"]) for item in assets}
            disk_assets = {path.name for path in (staging / "assets").iterdir() if path.is_file()}
            if disk_assets != asset_names:
                raise ValueError("template package assets do not exactly match metadata")
            for item in assets:
                asset = staging / "assets" / str(item["asset"])
                if asset.stat().st_size != int(item["bytes"]) or _sha256(asset) != item["sha256"]:
                    raise ValueError(f"template asset failed integrity validation: {item['asset']}")
            if not isinstance(payload, dict):
                raise ValueError("template project payload must be a JSON object")
            project = _validated_package_project_payload(payload, asset_names)
            if len(project.tracks) != int(metadata.get("track_count", len(project.tracks)) or 0):
                raise ValueError("template track-count metadata is inconsistent")
            for raw in _walk_template_metadata_nonlabel_strings(metadata):
                if is_absolute_filesystem_path(raw):
                    raise ValueError("template metadata contains a non-portable absolute path")

            with exclusive_file_lock(self.root / ".templates.lock"):
                template_id = original_id if not (self.root / original_id).exists() else new_id("template")
                metadata = dict(metadata)
                metadata["id"] = template_id
                if template_id != original_id:
                    metadata["source_template_id"] = original_id
                metadata["imported_from_package"] = True
                metadata["updated_at"] = time.time()
                (staging / "template.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
                (staging / "bdf-template.json").unlink(missing_ok=True)
                final = self.root / template_id
                atomic_replace(staging, final)
            return dict(metadata)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, zlib.error, RuntimeError, NotImplementedError) as exc:
            shutil.rmtree(staging, ignore_errors=True)
            raise ValueError("template package is corrupt or uses an unsupported zip encoding") from exc
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def detach_instance_assets(self, project: Project) -> Project:
        """Copy any template-instance assets referenced by ``project`` into its own directory."""
        instances_root = self.instances_root.resolve(strict=False)
        own_root = (self.instances_root / project.id).resolve(strict=False)
        candidates = list(_required_project_media_paths(project))
        for track in project.tracks:
            if track.frozen is not None and track.frozen.audio_path:
                candidates.append(track.frozen.audio_path)

        to_copy: list[tuple[str, Path]] = []
        for raw in dict.fromkeys(candidates):
            try:
                resolved = Path(raw).resolve(strict=False)
            except OSError:
                continue
            if resolved.is_relative_to(instances_root) and not resolved.is_relative_to(own_root) and resolved.is_file():
                to_copy.append((raw, resolved))
        if not to_copy:
            return project

        own_assets = self.instances_root / project.id / "assets"
        own_assets.mkdir(parents=True, exist_ok=True)
        mapping: dict[str, str] = {}
        copied_by_resolved: dict[Path, Path] = {}
        try:
            for index, (raw, resolved) in enumerate(to_copy):
                destination = copied_by_resolved.get(resolved)
                if destination is None:
                    candidate_dst = own_assets / resolved.name
                    if candidate_dst.exists():
                        candidate_dst = own_assets / f"{index:03d}-{resolved.name}"
                    shutil.copy2(resolved, candidate_dst)
                    copied_by_resolved[resolved] = candidate_dst
                    destination = candidate_dst
                mapping[raw] = str(destination)
                mapping[str(resolved)] = str(destination)
            rewritten = _rewrite_strings(project.model_dump(mode="json"), mapping)
            detached = Project.model_validate(rewritten)
            _refresh_frozen_track_source_hashes(detached)
            return detached
        except Exception:
            shutil.rmtree(self.instances_root / project.id, ignore_errors=True)
            raise

    def cleanup_instance_assets(
        self,
        project_id: str,
        store: ProjectStore | None = None,
        projects_dir: Path | None = None,
    ) -> None:
        safe = "".join(ch for ch in project_id if ch.isalnum() or ch in {"_", "-"})
        if not safe or safe != project_id:
            return
        target_dir = self.instances_root / safe
        if not target_dir.exists():
            return

        candidate_projects_dir: Path | None = None
        if store is not None:
            candidate_projects_dir = store.root
        elif projects_dir is not None:
            candidate_projects_dir = Path(projects_dir)
        elif self.projects_root is not None:
            candidate_projects_dir = self.projects_root
        elif (self.instances_root.parent / "projects").is_dir():
            candidate_projects_dir = self.instances_root.parent / "projects"

        still_referenced: set[Path] = set()
        if candidate_projects_dir is not None and candidate_projects_dir.is_dir():
            for path in sorted(candidate_projects_dir.glob("*.bdfproj")):
                if path.name == f"{safe}.bdfproj":
                    continue
                try:
                    other = Project.load(path)
                except Exception:
                    continue
                if other.id == safe:
                    continue
                refs = list(_required_project_media_paths(other))
                for track in other.tracks:
                    if track.frozen is not None and track.frozen.audio_path:
                        refs.append(track.frozen.audio_path)
                for raw in refs:
                    try:
                        still_referenced.add(Path(raw).resolve(strict=False))
                    except OSError:
                        continue

        if not still_referenced:
            shutil.rmtree(target_dir, ignore_errors=True)
            return

        for dirpath, dirnames, filenames in os.walk(target_dir, topdown=False, followlinks=False):
            current = Path(dirpath)
            for fname in filenames:
                file_path = current / fname
                if file_path.is_symlink():
                    file_path.unlink(missing_ok=True)
                    continue
                try:
                    resolved = file_path.resolve(strict=False)
                except OSError:
                    resolved = file_path
                if resolved not in still_referenced:
                    file_path.unlink(missing_ok=True)
            for dname in dirnames:
                sub_dir = current / dname
                if sub_dir.is_symlink():
                    sub_dir.unlink(missing_ok=True)
                    continue
                try:
                    sub_dir.rmdir()
                except OSError:
                    pass
        try:
            target_dir.rmdir()
        except OSError:
            pass

    def delete_template(self, template_id: str) -> bool:
        directory = self._template_dir(template_id)
        if not directory.exists():
            return False
        # Deletion is the remediation path for corrupt local template directories;
        # instantiation/listing validate metadata strictly, but delete must not.
        shutil.rmtree(directory)
        return True
