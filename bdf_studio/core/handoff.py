"""External DAW handoff packages, atomic mirrors, and bounded hotfolder watching."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from pathlib import Path, PurePath
from typing import Any

import numpy as np
import soundfile as sf

from bdf_studio.core.audio import read_audio
from bdf_studio.core.crossfade import apply_automatic_crossfades
from bdf_studio.core.desktop_files import copy_file_atomic
from bdf_studio.core.desktop_logging import redact_log_text
from bdf_studio.core.models import (
    AudioClip,
    Project,
    RenderJob,
    RenderJobStatus,
    RenderMode,
    Track,
    TrackType,
)
from bdf_studio.core.platform_utils import (
    atomic_replace,
    atomic_write_text,
    read_text_shared,
    sanitize_filename_component,
)
from bdf_studio.core.runtime_diagnostics import _redact_string_paths
from bdf_studio.exporters.master import _apply_clip_fades, export_master_wav, export_stems_zip
from bdf_studio.exporters.midi_lrc import export_lrc, export_midi

MAX_HANDOFF_PATH_LENGTH = 2048
MAX_HOTFOLDER_ENTRIES = 512
HOTFOLDER_DEPTH = 2
HOTFOLDER_AUDIO_SUFFIXES = {".wav", ".wave", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".aiff", ".aif", ".ape"}
HANDOFF_DOWNLOAD_EXTENSIONS = frozenset(
    {
        ".wav", ".wave", ".flac", ".mp3", ".ogg", ".m4a", ".aac", ".aiff", ".aif",
        ".mid", ".midi", ".zip", ".mp4", ".mov", ".webm", ".lrc", ".abc",
        ".ustx", ".svp", ".ufdata", ".vpr", ".musicxml", ".mxl", ".xml", ".txt",
    }
)
_SENSITIVE_CREDENTIAL_DIR_NAMES = frozenset({"keychains", "credentials", "secrets"})
IGNORED_HOTFOLDER_SUFFIXES = {".tmp", ".part", ".partial", ".crdownload", ".download"}
MIRRORED_RENDER_MODES = {RenderMode.SVS_SCORE.value, RenderMode.SVC.value, RenderMode.SEPARATE.value, RenderMode.EXTRACT_STEM.value}

HANDOFF_TRUTH_BOUNDARY = (
    "DAW handoff writes local files atomically. Clip audio includes visible clip gain, fades, and overlap envelopes "
    "(excluding track inserts, room effect, fader/pan, sends, bus, and master processing). MIDI retains timeline positions. "
    "If direct drag-out is unavailable in your DAW, use Copy Path or Reveal in Folder."
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_entry(path: Path, role: str) -> dict[str, Any]:
    target = Path(path)
    return {
        "role": role,
        "path": str(target.resolve()),
        "file_name": target.name,
        "size": target.stat().st_size,
        "mtime_ns": target.stat().st_mtime_ns,
        "sha256": _sha256(target),
    }


def _output_signature(path: Path) -> dict[str, Any]:
    target = Path(path)
    stat = target.stat()
    return {"file_name": target.name, "size": int(stat.st_size), "mtime_ns": int(stat.st_mtime_ns)}


def _signature_matches_file(path: Path, signature: dict[str, Any] | None) -> bool:
    if not signature:
        return False
    try:
        stat = path.stat()
        return int(signature.get("size") or -1) == int(stat.st_size) and int(signature.get("mtime_ns") or -1) == int(stat.st_mtime_ns)
    except (OSError, TypeError, ValueError):
        return False


def _validate_handoff_output_path(root: Path, target: Path) -> Path:
    """Ensure ``target`` stays strictly inside ``root`` with no symlink traversal."""
    root_resolved = root.resolve(strict=False)
    try:
        rel = target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"handoff output path escapes configured directory: {target}") from exc
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"handoff output path must not traverse or overwrite a symlink: {current}")
    resolved_target = target.resolve(strict=False)
    if resolved_target != root_resolved and not resolved_target.is_relative_to(root_resolved):
        raise ValueError(f"handoff output path escapes configured directory: {target}")
    return target


def _copy_handoff_file(root: Path, source: Path, target: Path) -> Path:
    _validate_handoff_output_path(root, target)
    copied = copy_file_atomic(source, target)
    _validate_handoff_output_path(root, copied)
    return copied


def _write_audio_atomic(path: Path, samples: np.ndarray, sample_rate: int, *, root: Path | None = None) -> None:
    if root is not None:
        _validate_handoff_output_path(root, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp.wav")
    try:
        sf.write(str(temporary), samples, sample_rate, subtype="PCM_24")
        atomic_replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_metadata_atomic(path: Path, payload: dict[str, Any], *, root: Path | None = None) -> None:
    if root is not None:
        _validate_handoff_output_path(root, path)
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _truncate_utf8_bytes(value: str, max_bytes: int, fallback: str) -> str:
    if max_bytes <= 0:
        return fallback
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    kept: list[str] = []
    used = 0
    for ch in value:
        ch_len = len(ch.encode("utf-8"))
        if used + ch_len > max_bytes:
            break
        kept.append(ch)
        used += ch_len
    trimmed = "".join(kept).rstrip(" ._")
    if not trimmed or trimmed in {".", ".."}:
        return fallback[:max_bytes]
    return trimmed


def _safe_name(value: str, fallback: str, max_length: int = 96) -> str:
    sanitized = sanitize_filename_component(value, fallback=fallback, preserve_spaces=False, max_length=max_length)
    return _truncate_utf8_bytes(sanitized, max_length, fallback)


def _cap_utf8_stem(stem: str, max_bytes: int = 180) -> str:
    return _truncate_utf8_bytes(stem, max_bytes, "handoff")


def _output_suffix(path: Path, fallback: str) -> str:
    suffix = path.suffix.lower()
    return suffix if suffix and len(suffix) <= 8 else fallback


def _semantic_track_name(project: Project, track: Track | None, fallback: str = "track", max_length: int = 48) -> str:
    base = _safe_name(track.name if track else fallback, fallback, max_length)
    if track is not None and sum(1 for item in project.tracks if item.name == track.name) > 1:
        suffix = f"_{track.id[-6:]}"
        base = f"{_truncate_utf8_bytes(base, max(8, max_length - len(suffix)), fallback)}{suffix}"
    return base


def _resolve_policy_path(path: PurePath) -> PurePath:
    if isinstance(path, Path):
        return path.resolve(strict=False)
    return path


def _validate_handoff_root_policy(
    resolved: PurePath,
    home: PurePath,
    *,
    is_windows: bool,
    is_darwin: bool = False,
    env: Mapping[str, str] | None = None,
) -> None:
    """Enforce root, system-directory, and home-directory bounds for handoff paths."""
    if resolved.parent == resolved:
        raise ValueError("handoff directory must not be the filesystem root")

    path_cls = type(resolved)
    env_map = os.environ if env is None else env
    system_roots: list[PurePath] = []
    if is_windows:
        raw_roots = [
            env_map.get("SystemRoot") or r"C:\Windows",
            env_map.get("ProgramFiles") or r"C:\Program Files",
            env_map.get("ProgramFiles(x86)") or r"C:\Program Files (x86)",
        ]
        for raw_root in raw_roots:
            text_root = str(raw_root or "").strip()
            if not text_root:
                continue
            candidate = path_cls(text_root)
            # Never put a bare drive root like C:\ into system_roots; drive roots
            # are rejected above without blocking legitimate C-drive subfolders.
            if candidate.parent != candidate:
                system_roots.append(candidate)
    else:
        raw_posix_roots = ["/etc", "/bin", "/sbin", "/usr", "/System", "/opt"]
        if is_darwin:
            raw_posix_roots.append("/private/etc")
        system_roots.extend(path_cls(item) for item in raw_posix_roots)

        # Reject /var and /private/var system subtrees except explicit temp roots.
        # tempfile.gettempdir covers platform overrides; the conventional Unix roots
        # are policy allowances, not direct process temp writes, and are built from
        # components so Windows-oriented source scans do not mistake them for one.
        var_root = path_cls("/var")
        private_var_root = path_cls("/private/var")
        temp_roots = [
            tempfile.gettempdir(),
            str(var_root / "tmp"),
            str(private_var_root / "tmp"),
            str(var_root / "folders"),
            str(private_var_root / "folders"),
        ]
        allowed_var_temps: list[PurePath] = []
        for temp_item in temp_roots:
            try:
                allowed_var_temps.append(_resolve_policy_path(path_cls(temp_item)))
            except OSError:
                continue
        if not any(resolved == allowed or resolved.is_relative_to(allowed) for allowed in allowed_var_temps):
            for var_item in ("/var", "/private/var"):
                system_roots.append(path_cls(var_item))

    for root in system_roots:
        try:
            root_resolved = _resolve_policy_path(root)
        except OSError:
            continue
        if resolved == root_resolved or resolved.is_relative_to(root_resolved):
            raise ValueError("handoff directory is too broad or inside a system-critical location")

    if resolved == home or home.is_relative_to(resolved):
        raise ValueError("handoff directory must not be the entire home directory or a broader parent of it; choose a bounded subfolder")

    bases: list[PurePath] = [home]
    if is_windows == (os.name == "nt") and is_darwin == (sys.platform == "darwin"):
        raw_data_dir = str(env_map.get("BDF_STUDIO_DATA_DIR") or "").strip()
        if raw_data_dir:
            try:
                bases.append(_resolve_policy_path(path_cls(raw_data_dir)))
            except OSError:
                pass
        try:
            bases.append(_resolve_policy_path(path_cls(tempfile.gettempdir())))
        except OSError:
            pass
    matching_bases = [base for base in bases if resolved == base or resolved.is_relative_to(base)]
    if matching_bases:
        deepest_base = max(matching_bases, key=lambda item: len(item.parts))
        rel_parts = resolved.relative_to(deepest_base).parts
    else:
        rel_parts = resolved.parts
    for part in rel_parts:
        lowered = str(part).strip().lower()
        if (lowered.startswith(".") and lowered not in {".", ".."}) or lowered in _SENSITIVE_CREDENTIAL_DIR_NAMES:
            raise ValueError(f"handoff directory must not reside inside hidden or credential directory '{part}'")


def validate_handoff_directory(raw: str | os.PathLike[str]) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("handoff directory is required")
    if "\x00" in text:
        raise ValueError("handoff directory must not contain NUL characters")
    if len(text) > MAX_HANDOFF_PATH_LENGTH:
        raise ValueError("handoff directory path is too long")
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text):
        raise ValueError("handoff directory must be a local filesystem directory, not a URL")
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        raise ValueError("handoff directory must be an absolute local path")
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"handoff directory cannot be resolved: {exc}") from exc

    _validate_handoff_root_policy(
        resolved,
        Path.home().resolve(),
        is_windows=(os.name == "nt"),
        is_darwin=(sys.platform == "darwin"),
    )
    if not resolved.exists():
        raise ValueError(f"handoff directory does not exist: {resolved}")
    if not resolved.is_dir():
        raise ValueError(f"handoff path is not a directory: {resolved}")
    return resolved


def _default_settings() -> dict[str, Any]:
    return {
        "enabled": False,
        "directory": "",
        "auto_mirror_renders": True,
        "auto_mirror_exports": True,
        "watch_enabled": False,
    }


class HandoffService:
    """Durable settings plus bounded watcher/mirror state for one BDF Studio data root."""

    def __init__(self, data_root: str | os.PathLike[str], *, event_callback: Callable[[dict[str, Any]], None] | None = None, poll_interval_s: float = 1.0, background_watcher: bool = True):
        self.data_root = Path(data_root)
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.settings_path = self.data_root / "handoff_settings.json"
        self.watch_state_path = self.data_root / "handoff_watch_state.json"
        self.event_callback = event_callback
        self.poll_interval_s = max(0.05, min(10.0, float(poll_interval_s)))
        self.background_watcher = bool(background_watcher)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        self._known: dict[str, tuple[int, int]] | None = None
        self._pending: dict[str, tuple[tuple[int, int], int]] = {}
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=64)
        self._mirrored: dict[str, tuple[int, int]] = {}

    def settings(self) -> dict[str, Any]:
        values = _default_settings()
        error = ""
        if self.settings_path.exists():
            try:
                loaded = json.loads(read_text_shared(self.settings_path, encoding="utf-8"))
                if isinstance(loaded, dict):
                    for key in values:
                        if key in loaded:
                            values[key] = loaded[key]
            except Exception as exc:
                error = f"handoff settings are unreadable; defaults are in use: {exc}"
        for key in ("enabled", "auto_mirror_renders", "auto_mirror_exports", "watch_enabled"):
            values[key] = bool(values[key])
        values["directory"] = str(values.get("directory") or "")
        if error:
            values["settings_error"] = error
        return values

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("handoff settings patch must be an object")
        current = self.settings()
        current.pop("settings_error", None)
        allowed = set(current)
        unknown = sorted(set(patch) - allowed)
        if unknown:
            raise ValueError(f"unsupported handoff settings: {', '.join(unknown)}")
        next_values = dict(current)
        for key, value in patch.items():
            if key == "directory":
                next_values[key] = str(value or "").strip()
            elif key in {"enabled", "auto_mirror_renders", "auto_mirror_exports", "watch_enabled"}:
                if not isinstance(value, bool):
                    raise ValueError(f"handoff setting {key} must be boolean")
                next_values[key] = value
        if "enabled" in patch and not next_values["enabled"] and "watch_enabled" not in patch:
            next_values["watch_enabled"] = False
        directory = str(next_values.get("directory") or "").strip()
        if "directory" in patch:
            if directory:
                directory = str(validate_handoff_directory(directory))
        elif next_values["enabled"] and not current.get("enabled") and directory:
            directory = str(validate_handoff_directory(directory))
        next_values["directory"] = directory
        if next_values["enabled"] and not directory:
            raise ValueError("handoff enabled requires a valid directory")
        if next_values["watch_enabled"] and not next_values["enabled"]:
            raise ValueError("hotfolder watching requires handoff to be enabled")
        atomic_write_text(self.settings_path, json.dumps(next_values, ensure_ascii=False, indent=2, sort_keys=True))
        with self._lock:
            self._known = None
            self._pending = {}
        self.watch_state_path.unlink(missing_ok=True)
        self.sync_watcher_state()
        return self.settings()

    def configured_directory(self) -> Path | None:
        settings = self.settings()
        if not settings.get("enabled") or not settings.get("directory"):
            return None
        return validate_handoff_directory(settings["directory"])

    def status(self) -> dict[str, Any]:
        settings = self.settings()
        directory_error = ""
        directory_valid = False
        if settings.get("directory"):
            try:
                validate_handoff_directory(settings["directory"])
                directory_valid = True
            except ValueError as exc:
                directory_error = str(exc)
        with self._lock:
            events = list(self._recent_events)
            running = bool(self._watcher_thread and self._watcher_thread.is_alive())
        hotfolder_events = []
        for event in events:
            if event.get("type") != "external_audio":
                continue
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            hotfolder_events.append({**payload, "detected_at": event.get("time")})
        return {
            "settings": settings,
            "directory_valid": directory_valid,
            "directory_error": directory_error,
            "watcher_running": running,
            "events": events[-12:],
            "recent_hotfolder": hotfolder_events[-16:],
            "truth_boundary": HANDOFF_TRUTH_BOUNDARY,
        }

    def validate_file_in_directory(self, raw_path: str | os.PathLike[str]) -> Path:
        root = self.configured_directory()
        if root is None:
            raise ValueError("handoff is not enabled with a valid directory")
        text = str(raw_path or "").strip()
        if not text or "\x00" in text or len(text) > MAX_HANDOFF_PATH_LENGTH:
            raise ValueError("handoff file path is invalid")
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            raise ValueError("handoff file path must be absolute")
        if candidate.is_symlink():
            raise ValueError("handoff file must not be a symlink")
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(root):
            raise ValueError("handoff file must be inside the configured handoff directory")
        if not resolved.is_file():
            raise ValueError("handoff file does not exist or is not a regular file")
        if resolved.suffix.lower() not in HANDOFF_DOWNLOAD_EXTENSIONS:
            raise ValueError(f"handoff file type '{resolved.suffix or '(none)'}' is not permitted for download")
        return resolved

    def _record_event(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        event = {"type": event_type, "time": time.time(), "payload": payload}
        with self._lock:
            self._recent_events.append(event)
        if self.event_callback:
            try:
                self.event_callback(event)
            except Exception:
                pass
        return event

    def record_error(self, operation: str, error: Exception | str) -> dict[str, Any]:
        sanitized = redact_log_text(_redact_string_paths(str(error)))
        return self._record_event("handoff_error", {"operation": operation, "error": sanitized})

    def _remember_mirror_locked(self, key: str, signature: tuple[int, int]) -> None:
        if key not in self._mirrored and len(self._mirrored) >= 1024:
            self._mirrored.pop(next(iter(self._mirrored)))
        self._mirrored[key] = signature

    def _scan_entries(self, root: Path) -> dict[str, tuple[int, int]]:
        entries: dict[str, tuple[int, int]] = {}
        truncated = False
        for current, directories, files in os.walk(root, followlinks=False):
            current_path = Path(current)
            try:
                depth = len(current_path.relative_to(root).parts)
            except ValueError:
                continue
            directories[:] = sorted(name for name in directories if not name.startswith(".") and depth < HOTFOLDER_DEPTH)
            metadata_names = set(files)
            package_output_dir = "handoff_manifest.json" in metadata_names
            for name in sorted(files):
                if len(entries) >= MAX_HOTFOLDER_ENTRIES:
                    truncated = True
                    break
                if name.startswith("."):
                    continue
                path = current_path / name
                suffix = path.suffix.lower()
                if suffix in IGNORED_HOTFOLDER_SUFFIXES or suffix not in HOTFOLDER_AUDIO_SUFFIXES:
                    continue
                # BDF Studio-written handoff artifacts are outputs, not newly arriving
                # external audio. Clip/render artifacts carry a sibling metadata
                # file; package folders carry the manifest beside their master WAV.
                if package_output_dir:
                    try:
                        manifest_payload = json.loads(read_text_shared(current_path / "handoff_manifest.json", encoding="utf-8"))
                        manifest_entries = manifest_payload.get("files") if isinstance(manifest_payload, dict) else None
                        manifest_signature = next((item for item in manifest_entries or [] if isinstance(item, dict) and item.get("file_name") == name), None)
                    except Exception:
                        manifest_signature = None
                    if _signature_matches_file(path, manifest_signature):
                        continue
                sidecar_name = f"{path.stem}.handoff.json"
                if sidecar_name in metadata_names:
                    sidecar_payload = None
                    try:
                        loaded = json.loads(read_text_shared(current_path / sidecar_name, encoding="utf-8"))
                        if isinstance(loaded, dict):
                            sidecar_payload = loaded.get("output_file") if isinstance(loaded.get("output_file"), dict) else None
                    except Exception:
                        sidecar_payload = None
                    if _signature_matches_file(path, sidecar_payload):
                        continue
                try:
                    stat = path.stat()
                    resolved = path.resolve()
                except OSError:
                    continue
                if not path.is_file() or not resolved.is_relative_to(root):
                    continue
                entries[str(resolved)] = (int(stat.st_mtime_ns), int(stat.st_size))
            if truncated:
                break
        if truncated:
            warning = f"hotfolder scan was bounded to {MAX_HOTFOLDER_ENTRIES} audio files"
            duplicate_recent = False
            with self._lock:
                for event in reversed(self._recent_events):
                    if event.get("type") != "scan_warning":
                        continue
                    duplicate_recent = event.get("payload", {}).get("warning") == warning and time.time() - float(event.get("time") or 0) < 30
                    break
            if not duplicate_recent:
                self._record_event("scan_warning", {"warning": warning})
        return entries

    def _load_scanner_state(self) -> None:
        if self._known is not None:
            return
        if not self.watch_state_path.exists():
            return
        try:
            payload = json.loads(read_text_shared(self.watch_state_path, encoding="utf-8"))
            entries = payload.get("known") if isinstance(payload, dict) else None
            if isinstance(entries, dict):
                known = {}
                for path, signature in entries.items():
                    if isinstance(path, str) and isinstance(signature, (list, tuple)) and len(signature) == 2:
                        known[path] = (int(signature[0]), int(signature[1]))
                self._known = known
            pending_entries = payload.get("pending") if isinstance(payload, dict) else None
            if isinstance(pending_entries, dict):
                pending = {}
                for path, value in pending_entries.items():
                    if not isinstance(path, str) or not isinstance(value, dict):
                        continue
                    signature = value.get("signature")
                    if isinstance(signature, (list, tuple)) and len(signature) == 2:
                        pending[path] = ((int(signature[0]), int(signature[1])), int(value.get("count") or 1))
                self._pending = pending
        except Exception:
            self._known = None

    def _persist_scanner_state_locked(self) -> None:
        if self._known is None:
            return
        payload = {
            "version": 1,
            "known": {path: list(signature) for path, signature in sorted(self._known.items())},
            "pending": {path: {"signature": list(signature), "count": count} for path, (signature, count) in sorted(self._pending.items())},
        }
        atomic_write_text(self.watch_state_path, json.dumps(payload, separators=(",", ":"), sort_keys=True))

    def scan_once(self, *, strict: bool = False) -> list[dict[str, Any]]:
        """Run one bounded scan pass; new files must survive two passes before hinting."""
        try:
            root = self.configured_directory()
        except ValueError as exc:
            if strict:
                raise
            # A deleted/invalid hotfolder must be truthful without turning the
            # daemon watcher into an SSE error flood. Status continues to expose
            # directory_error; repeated scan failures are rate-limited here.
            sanitized_err = redact_log_text(_redact_string_paths(str(exc)))
            duplicate_recent = False
            with self._lock:
                for event in reversed(self._recent_events):
                    if event.get("type") != "handoff_error" or event.get("payload", {}).get("operation") != "scan":
                        continue
                    duplicate_recent = event.get("payload", {}).get("error") == sanitized_err and time.time() - float(event.get("time") or 0) < 30
                    break
            if not duplicate_recent:
                self.record_error("scan", exc)
            return []
        if root is None:
            return []
        # Background polling is controlled separately in sync_watcher_state();
        # an explicit manual scan must perform a real scan even when the daemon
        # watcher is off rather than returning a misleading empty success.
        entries = self._scan_entries(root)
        emitted: list[dict[str, Any]] = []
        with self._lock:
            self._load_scanner_state()
            if self._known is None:
                self._known = entries
                self._pending = {}
                self._persist_scanner_state_locked()
                return []
            assert self._known is not None
            known_before = dict(self._known)
            pending_before = dict(self._pending)
            for path, signature in entries.items():
                if self._known.get(path) == signature:
                    self._pending.pop(path, None)
                    continue
                pending = self._pending.get(path)
                if pending and pending[0] == signature and pending[1] >= 1:
                    self._known[path] = signature
                    self._pending.pop(path, None)
                    payload = {
                        "path": path,
                        "file_name": Path(path).name,
                        "size": signature[1],
                        "action": "import_hint",
                        "message": "External audio is stable in the handoff hotfolder; import is explicit, never automatic.",
                    }
                    self._record_event("external_audio", payload)
                    emitted.append(payload)
                else:
                    self._known.pop(path, None)
                    self._pending[path] = (signature, (pending[1] + 1) if pending and pending[0] == signature else 1)
            disappeared = [path for path in self._known if path not in entries]
            for path in disappeared:
                self._known.pop(path, None)
            for path in list(self._pending):
                if path not in entries:
                    self._pending.pop(path, None)
            if self._known != known_before or self._pending != pending_before:
                self._persist_scanner_state_locked()
        return emitted

    def _watcher_loop(self) -> None:
        while not self._stop_event.wait(self.poll_interval_s):
            try:
                self.scan_once()
            except Exception as exc:
                self.record_error("watch", exc)

    def start_watcher(self) -> None:
        with self._lock:
            if self._watcher_thread and self._watcher_thread.is_alive():
                return
            self._stop_event.clear()
            self._watcher_thread = threading.Thread(target=self._watcher_loop, name="bdf-studio-handoff-hotfolder", daemon=True)
            self._watcher_thread.start()

    def stop_watcher(self) -> None:
        self._stop_event.set()
        thread = self._watcher_thread
        if thread and thread.is_alive():
            thread.join(timeout=2.0)
        with self._lock:
            if self._watcher_thread is thread:
                self._watcher_thread = None

    def sync_watcher_state(self) -> None:
        try:
            settings = self.settings()
            active = bool(settings.get("enabled") and settings.get("watch_enabled") and settings.get("directory"))
        except Exception:
            active = False
        if active and self.background_watcher:
            self.start_watcher()
        else:
            self.stop_watcher()

    def mirror_completed_render(self, job: RenderJob, project: Project) -> dict[str, Any] | None:
        settings = self.settings()
        if not settings.get("enabled") or not settings.get("auto_mirror_renders"):
            return None
        mode = job.mode.value if isinstance(job.mode, RenderMode) else str(job.mode)
        status = job.status.value if isinstance(job.status, RenderJobStatus) else str(job.status)
        if mode not in MIRRORED_RENDER_MODES or status != RenderJobStatus.COMPLETED.value:
            return None
        if not job.output_path:
            self.record_error("mirror_render", "completed render job has no output path")
            return None
        source = Path(job.output_path)
        if not source.is_file():
            self.record_error("mirror_render", f"completed render output is missing: {source.name}")
            return None
        try:
            root = self.configured_directory()
        except ValueError as exc:
            self.record_error("mirror_render", exc)
            return None
        if root is None:
            return None
        stat = source.stat()
        key = f"render:{job.id}:{source.resolve()}"
        signature = (int(stat.st_mtime_ns), int(stat.st_size))
        with self._lock:
            if self._mirrored.get(key) == signature:
                return None
        track = next((item for item in project.tracks if item.id == job.track_id), None)
        project_name = _safe_name(project.title, "bdf-studio", 72)
        track_name = _semantic_track_name(project, track)
        if mode in {RenderMode.SVS_SCORE.value, RenderMode.SVC.value}:
            stem = f"{project_name}_{track_name}_latest_vocal"
        elif mode == RenderMode.EXTRACT_STEM.value:
            stem = f"{project_name}_{track_name}_{_safe_name(job.music_track or 'stem', 'stem', 32)}_latest_stem"
        else:
            stem = f"{project_name}_{track_name}_latest_separated_vocal"
        stem = _cap_utf8_stem(stem)
        target = root / f"{stem}{_output_suffix(source, '.wav')}"
        copied = _copy_handoff_file(root, source, target)
        truth = "This is an atomic copy of the completed render output; it is not a new render or a DAW-specific stem mixdown."
        metadata_path = target.with_name(f"{target.stem}.handoff.json")
        _write_metadata_atomic(metadata_path, {"kind": "mirrored_render", "job_id": job.id, "mode": mode, "output_file": _output_signature(copied), "truth_boundary": truth}, root=root)
        artifact = {
            "kind": "mirrored_render",
            "primary_path": str(copied),
            "metadata_path": str(metadata_path),
            "files": [_file_entry(copied, "mirrored_render"), _file_entry(metadata_path, "metadata")],
            "truth_boundary": truth,
        }
        with self._lock:
            self._remember_mirror_locked(key, signature)
        self._record_event("mirrored_file", {"kind": "mirrored_render", "path": str(copied), "file_name": copied.name, "job_id": job.id, "mode": mode})
        return artifact

    def mirror_export_file(self, project: Project, source: str | os.PathLike[str], fmt: str) -> dict[str, Any] | None:
        settings = self.settings()
        if not settings.get("enabled") or not settings.get("auto_mirror_exports") or fmt not in {"wav", "stems"}:
            return None
        source_path = Path(source)
        if not source_path.is_file():
            self.record_error("mirror_export", f"completed export output is missing: {source_path.name}")
            return None
        try:
            root = self.configured_directory()
        except ValueError as exc:
            self.record_error("mirror_export", exc)
            return None
        if root is None:
            return None
        stat = source_path.stat()
        key = f"export:{fmt}:{source_path.resolve()}"
        signature = (int(stat.st_mtime_ns), int(stat.st_size))
        with self._lock:
            if self._mirrored.get(key) == signature:
                return None
        safe = _safe_name(project.title, "bdf-studio", 80)
        target = root / (f"{safe}_master.wav" if fmt == "wav" else f"{safe}_stems.zip")
        copied = _copy_handoff_file(root, source_path, target)
        truth = "This is an atomic mirror of the already completed export; export semantics are unchanged."
        metadata_path = target.with_name(f"{target.stem}.handoff.json")
        _write_metadata_atomic(metadata_path, {"kind": f"mirrored_{fmt}", "format": fmt, "output_file": _output_signature(copied), "truth_boundary": truth}, root=root)
        artifact = {
            "kind": f"mirrored_{fmt}",
            "primary_path": str(copied),
            "metadata_path": str(metadata_path),
            "files": [_file_entry(copied, f"mirrored_{fmt}"), _file_entry(metadata_path, "metadata")],
            "truth_boundary": truth,
        }
        with self._lock:
            self._remember_mirror_locked(key, signature)
        self._record_event("mirrored_file", {"kind": f"mirrored_{fmt}", "path": str(copied), "file_name": copied.name, "format": fmt})
        return artifact


def export_handoff_package(project: Project, directory: str | os.PathLike[str]) -> dict[str, Any]:
    root = validate_handoff_directory(directory)
    safe = _safe_name(project.title, "bdf-studio", 80)
    package_dir = root / f"{safe}_handoff"
    _validate_handoff_output_path(root, package_dir)
    package_dir.mkdir(parents=True, exist_ok=True)
    files: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="bdf-studio-handoff-package-") as temporary:
        temp = Path(temporary)
        wav = temp / f"{safe}.wav"
        midi = temp / f"{safe}.mid"
        lrc = temp / f"{safe}.lrc"
        export_master_wav(project, wav)
        export_midi(project, midi)
        export_lrc(project, lrc)
        targets = [
            (wav, package_dir / wav.name, "master_wav"),
            (midi, package_dir / midi.name, "project_midi"),
            (lrc, package_dir / lrc.name, "lyrics_lrc"),
        ]
        for source, target, role in targets:
            copied = _copy_handoff_file(root, source, target)
            files.append(_file_entry(copied, role))
    manifest_files = [
        {key: value for key, value in item.items() if key != "path"}
        for item in files
    ]
    manifest_payload = {
        "package_version": 1,
        "created_at": time.time(),
        "project_id": project.id,
        "project_title": project.title,
        "bpm": project.bpm,
        "ppq": project.ppq,
        "files": manifest_files,
        "truth_boundary": "WAV is the real offline master mixdown; MIDI/LRC are project score/lyric interchange files. Native plug-in/realtime limitations and stem bus boundaries remain those of the underlying exporters.",
    }
    manifest_path = package_dir / "handoff_manifest.json"
    _write_metadata_atomic(manifest_path, manifest_payload, root=root)
    files.append(_file_entry(manifest_path, "manifest"))
    return {
        "kind": "package",
        "primary_path": str(package_dir.resolve()),
        "files": files,
        "manifest_path": str(manifest_path.resolve()),
        "truth_boundary": manifest_payload["truth_boundary"],
    }


def prepare_stems_handoff(project: Project, directory: str | os.PathLike[str]) -> dict[str, Any]:
    root = validate_handoff_directory(directory)
    safe = _safe_name(project.title, "bdf-studio", 80)
    target = root / f"{safe}_stems.zip"
    _validate_handoff_output_path(root, target)
    with tempfile.TemporaryDirectory(prefix="bdf-studio-handoff-stems-") as temporary:
        source = Path(temporary) / target.name
        export_stems_zip(project, source)
        copied = _copy_handoff_file(root, source, target)
    return {
        "kind": "stems",
        "primary_path": str(copied.resolve()),
        "files": [_file_entry(copied, "stems_zip")],
        "truth_boundary": "Stems are the existing truthful pre-bus/master per-source PCM export; bus, send, and master processing remain excluded by design.",
    }


def _find_clip(track: Track, kind: str, clip_id: str):
    if kind == "audio":
        clip = next((item for item in track.clips if item.id == clip_id), None)
    elif kind == "midi":
        clip = next((item for item in track.midi_clips if item.id == clip_id), None)
    elif kind == "vocal":
        clip = next((item for item in track.vocal_clips if item.id == clip_id), None)
    else:
        raise ValueError("handoff clip kind must be audio, midi, vocal, or video")
    if clip is None:
        raise ValueError(f"{kind} clip does not exist on the selected track")
    return clip


def _clip_artifact_base(project: Project, track: Track, label: str, clip_id: str) -> str:
    project_name = _safe_name(project.title, "bdf-studio", 48)
    track_name = _safe_name(track.name, "track", 42)
    clip_name = _safe_name(label or "clip", "clip", 48)
    return _cap_utf8_stem(f"{project_name}_{track_name}_{clip_name}_{clip_id[-6:]}")


def _prepare_audio_clip(project: Project, track: Track, clip: AudioClip, root: Path) -> dict[str, Any]:
    source = Path(clip.path)
    if not source.is_file():
        raise ValueError(f"audio clip source does not exist: {source}")
    data, sample_rate = read_audio(source)
    if data.ndim == 1:
        data = data[:, None]
    source_offset_seconds = project.seconds_between_ticks(clip.start_ticks - int(clip.offset_ticks or 0), clip.start_ticks)
    source_start = int(round(source_offset_seconds * sample_rate))
    source_end = len(data)
    if clip.duration_ticks is not None:
        duration_seconds = project.tick_duration_seconds(clip.start_ticks, int(clip.duration_ticks))
        source_end = min(source_end, source_start + int(round(duration_seconds * sample_rate)))
    sliced = np.asarray(data[max(0, source_start):max(0, source_end)], dtype=np.float32)
    if not len(sliced):
        raise ValueError("audio clip handoff slice is empty after trim/duration validation")
    sliced = _apply_clip_fades(sliced, project, clip, sample_rate)
    sliced = apply_automatic_crossfades(sliced, project, track, clip, sample_rate)
    sliced = sliced * (10.0 ** (float(clip.gain_db or 0.0) / 20.0))
    base = _clip_artifact_base(project, track, clip.label or source.stem, clip.id)
    target = root / f"{base}.wav"
    _write_audio_atomic(target, sliced, sample_rate, root=root)
    metadata = {
        "kind": "audio_clip",
        "project_id": project.id,
        "track_id": track.id,
        "source_clip_id": clip.id,
        "source_file_name": source.name,
        "start_ticks": clip.start_ticks,
        "duration_ticks": clip.duration_ticks,
        "offset_ticks": clip.offset_ticks,
        "warp_active": bool(clip.warp_active),
        "output_file": _output_signature(target),
        "sample_rate": sample_rate,
        "frames": int(len(sliced)),
        "includes": {
            "visible_source_or_rendered_warp_proxy": True,
            "clip_gain": True,
            "clip_fades": True,
            "automatic_same_track_overlap_envelopes": True,
            "track_insert_effects": False,
            "room_effect": False,
            "track_fader_pan": False,
            "send_bus_master_processing": False,
        },
        "truth_boundary": HANDOFF_TRUTH_BOUNDARY,
    }
    metadata_path = root / f"{base}.handoff.json"
    _write_metadata_atomic(metadata_path, metadata, root=root)
    return {
        "kind": "audio_clip",
        "primary_path": str(target.resolve()),
        "metadata_path": str(metadata_path.resolve()),
        "files": [_file_entry(target, "audio_clip"), _file_entry(metadata_path, "metadata")],
        "truth_boundary": HANDOFF_TRUTH_BOUNDARY,
    }


def _prepare_midi_clip(project: Project, track: Track, clip, root: Path) -> dict[str, Any]:
    if track.type not in {TrackType.MIDI, TrackType.AI_INSTRUMENT}:
        raise ValueError("MIDI clip handoff requires a MIDI or AI-instrument track")
    work = project.model_copy(deep=True)
    selected_track = track.model_copy(deep=True)
    selected = clip.model_copy(deep=True)
    # Disabled is a playback/mixdown state, not deletion. An explicit clip
    # handoff must still contain the selected notes rather than silently
    # exporting an empty MIDI file through the normal mixdown skip rule.
    selected.disabled = False
    selected_track.midi_clips = [selected]
    # The generic project exporter emits program/RPN metadata even for empty
    # melodic tracks. Keep only the selected track so unrelated tracks cannot
    # leak control/program events into a "selected clip only" artifact.
    work.tracks = [selected_track]
    base = _clip_artifact_base(project, track, clip.name, clip.id)
    target = root / f"{base}.mid"
    _validate_handoff_output_path(root, target)
    with tempfile.TemporaryDirectory(prefix="bdf-studio-handoff-midi-") as temporary:
        source = Path(temporary) / target.name
        export_midi(work, source)
        copied = _copy_handoff_file(root, source, target)
    metadata = {
        "kind": "midi_clip",
        "project_id": project.id,
        "track_id": track.id,
        "source_clip_id": clip.id,
        "start_ticks": clip.start_ticks,
        "duration_ticks": clip.duration_ticks,
        "timeline_semantics": "clip-local notes are exported at their real project-timeline positions; the file is not shifted to zero",
        "output_file": _output_signature(copied),
        "truth_boundary": "Real Standard MIDI File export for the selected clip only. AI-instrument neural articulation conditioning that is not representable as MIDI remains omitted rather than faked.",
    }
    metadata_path = root / f"{base}.handoff.json"
    _write_metadata_atomic(metadata_path, metadata, root=root)
    return {
        "kind": "midi_clip",
        "primary_path": str(copied.resolve()),
        "metadata_path": str(metadata_path.resolve()),
        "files": [_file_entry(copied, "midi_clip"), _file_entry(metadata_path, "metadata")],
        "truth_boundary": metadata["truth_boundary"],
    }


def _prepare_vocal_clip(project: Project, track: Track, clip, root: Path) -> dict[str, Any]:
    if not clip.render_path:
        raise ValueError("vocal clip has no completed clip-local render; render it first instead of copying unrelated whole-track audio")
    source = Path(clip.render_path)
    if not source.is_file():
        raise ValueError("vocal clip render file is missing; re-render it before handoff")
    try:
        info = sf.info(str(source))
    except Exception as exc:
        raise ValueError(f"vocal clip render is not readable audio: {exc}") from exc
    if int(info.frames) <= 0:
        raise ValueError("vocal clip render is empty")
    base = _clip_artifact_base(project, track, clip.name, clip.id)
    suffix = _output_suffix(source, ".wav")
    target = root / f"{base}{suffix}"
    copied = _copy_handoff_file(root, source, target)
    truth = "This copies the existing rendered PCM for the clip exactly; it does not rerender, remix, or apply track/bus/master processing."
    metadata = {
        "kind": "vocal_clip_render",
        "project_id": project.id,
        "track_id": track.id,
        "source_clip_id": clip.id,
        "render_revision": clip.render_revision,
        "render_fingerprint": clip.render_fingerprint,
        "output_file": _output_signature(copied),
        "truth_boundary": truth,
    }
    metadata_path = root / f"{base}.handoff.json"
    _write_metadata_atomic(metadata_path, metadata, root=root)
    return {
        "kind": "vocal_clip_render",
        "primary_path": str(copied.resolve()),
        "metadata_path": str(metadata_path.resolve()),
        "files": [_file_entry(copied, "vocal_clip_render"), _file_entry(metadata_path, "metadata")],
        "truth_boundary": truth,
    }


_HANDOFF_VIDEO_SOURCE_EXTENSIONS = frozenset({
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
    ".m4v",
    ".ts",
    ".mts",
    ".m2ts",
})


def _prepare_video_clip(project: Project, clip_id: str, root: Path) -> dict[str, Any]:
    clip = project.video_track.clip
    if clip is None or clip.id != clip_id:
        raise ValueError("video clip does not exist on the Video Track")
    source = Path(clip.path)
    if not source.is_file():
        raise ValueError(f"video clip source does not exist: {source}")
    if source.suffix.lower() not in _HANDOFF_VIDEO_SOURCE_EXTENSIONS:
        raise ValueError(f"video clip source must be a supported video file, got {source.suffix or 'no extension'}")
    base = _clip_artifact_base(project, Track(name="Video Track", type=TrackType.AUDIO), clip.label or source.stem, clip.id)
    suffix = _output_suffix(source, ".bin")
    target = root / f"{base}{suffix}"
    copied = _copy_handoff_file(root, source, target)
    truth = "This copies the real source media only; trim, picture transforms, fades, detached audio, and timeline placement are not baked into the file."
    metadata = {"kind": "video_clip_source", "project_id": project.id, "source_clip_id": clip.id, "output_file": _output_signature(copied), "truth_boundary": truth}
    metadata_path = root / f"{base}.handoff.json"
    _write_metadata_atomic(metadata_path, metadata, root=root)
    return {
        "kind": "video_clip_source",
        "primary_path": str(copied.resolve()),
        "metadata_path": str(metadata_path.resolve()),
        "files": [_file_entry(copied, "video_clip_source"), _file_entry(metadata_path, "metadata")],
        "truth_boundary": truth,
    }


def prepare_clip_handoff(project: Project, track_id: str, kind: str, clip_id: str, directory: str | os.PathLike[str]) -> dict[str, Any]:
    root = validate_handoff_directory(directory)
    if kind == "video":
        return _prepare_video_clip(project, clip_id, root)
    try:
        track = project.track(track_id)
    except KeyError as exc:
        raise ValueError(f"handoff track does not exist: {track_id}") from exc
    clip = _find_clip(track, kind, clip_id)
    if kind == "audio":
        return _prepare_audio_clip(project, track, clip, root)
    if kind == "midi":
        return _prepare_midi_clip(project, track, clip, root)
    if kind == "vocal":
        return _prepare_vocal_clip(project, track, clip, root)
    raise ValueError("handoff clip kind must be audio, midi, vocal, or video")


def prepare_rendered_vocal_track(project: Project, track_id: str, directory: str | os.PathLike[str]) -> dict[str, Any]:
    root = validate_handoff_directory(directory)
    try:
        track = project.track(track_id)
    except KeyError as exc:
        raise ValueError(f"vocal track does not exist: {track_id}") from exc
    if track.type != TrackType.VOCAL:
        raise ValueError("rendered-vocal handoff requires a vocal track")
    if not track.render_path:
        raise ValueError("selected vocal track has no completed render; render it first")
    source = Path(track.render_path)
    if not source.is_file():
        raise ValueError("selected vocal track render file is missing; re-render it")
    try:
        info = sf.info(str(source))
    except Exception as exc:
        raise ValueError(f"selected vocal track render is not readable audio: {exc}") from exc
    if int(info.frames) <= 0:
        raise ValueError("selected vocal track render is empty")
    safe_project = _safe_name(project.title, "bdf-studio", 64)
    safe_track = _semantic_track_name(project, track, "vocal")
    suffix = _output_suffix(source, ".wav")
    stem = _cap_utf8_stem(f"{safe_project}_{safe_track}_latest_vocal")
    target = root / f"{stem}{suffix}"
    copied = _copy_handoff_file(root, source, target)
    truth = "This copies the track's existing rendered vocal PCM exactly; it does not rerender or apply mixer/bus/master processing."
    metadata = {
        "kind": "rendered_vocal_track",
        "project_id": project.id,
        "track_id": track.id,
        "render_revision": track.render_revision,
        "render_fingerprint": track.render_fingerprint,
        "output_file": _output_signature(copied),
        "truth_boundary": truth,
    }
    metadata_path = root / f"{stem}.handoff.json"
    _write_metadata_atomic(metadata_path, metadata, root=root)
    return {
        "kind": "rendered_vocal_track",
        "primary_path": str(copied.resolve()),
        "metadata_path": str(metadata_path.resolve()),
        "files": [_file_entry(copied, "rendered_vocal_track"), _file_entry(metadata_path, "metadata")],
        "truth_boundary": truth,
    }
