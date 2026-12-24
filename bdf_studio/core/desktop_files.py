"""Local file helpers for the native desktop shell."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from bdf_studio.core.platform_utils import atomic_replace, is_windows

MAX_DIALOG_FILE_TYPES = 8
MAX_DIALOG_FILE_TYPE_LENGTH = 256
MAX_LOCAL_PATH_LENGTH = 4096


def normalize_dialog_file_types(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        values: Iterable[Any] = [raw]
    elif isinstance(raw, (list, tuple)):
        values = raw
    else:
        return []
    normalized: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        cleaned = " ".join(value.strip().split())[:MAX_DIALOG_FILE_TYPE_LENGTH]
        if cleaned and cleaned not in normalized:
            normalized.append(cleaned)
        if len(normalized) >= MAX_DIALOG_FILE_TYPES:
            break
    return normalized


def dialog_paths(result: Any) -> list[str]:
    if result is None:
        return []
    if isinstance(result, (str, os.PathLike)):
        values = [result]
    elif isinstance(result, (list, tuple)):
        values = result
    else:
        return []
    paths: list[str] = []
    for value in values:
        if isinstance(value, (str, os.PathLike)) and str(value).strip():
            paths.append(str(value))
    return paths


def _clean_path(raw: str | os.PathLike[str], label: str) -> Path:
    text = str(raw or "")
    if not text.strip():
        raise ValueError(f"{label} path is required")
    if "\x00" in text:
        raise ValueError(f"{label} path contains invalid null character")
    if len(text) > MAX_LOCAL_PATH_LENGTH:
        raise ValueError(f"{label} path is too long")
    return Path(text).expanduser().resolve()


def validate_readable_file(raw: str | os.PathLike[str], allowed_suffixes: set[str] | None = None, label: str = "input") -> Path:
    path = _clean_path(raw, label)
    if not path.is_file():
        raise ValueError(f"{label} file does not exist or is not a regular file: {path.name}")
    if allowed_suffixes is not None and path.suffix.lower() not in allowed_suffixes:
        allowed = ", ".join(sorted(allowed_suffixes))
        raise ValueError(f"{label} file type must be one of: {allowed}")
    return path


def validate_export_target(raw: str | os.PathLike[str], label: str = "export target") -> Path:
    path = _clean_path(raw, label)
    if path.exists() and not path.is_file():
        raise ValueError(f"{label} is not a regular file: {path.name}")
    parent = path.parent
    if not parent.is_dir():
        raise ValueError(f"{label} folder does not exist: {parent.name}")
    return path


def copy_file_atomic(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> Path:
    src = validate_readable_file(source, label="export source")
    dst = validate_export_target(target)
    if src == dst:
        return dst
    temporary = dst.with_name(f".{dst.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        shutil.copyfile(src, temporary)
        atomic_replace(temporary, dst)
    finally:
        temporary.unlink(missing_ok=True)
    return dst


def reveal_command(path: str | os.PathLike[str], system: str | None = None) -> tuple[list[str], str]:
    target = _clean_path(path, "reveal")
    if not target.exists():
        raise ValueError(f"path does not exist: {target.name}")
    platform = (system or ("windows" if is_windows() else sys.platform)).lower()
    if platform.startswith("win"):
        if target.is_file():
            return ["explorer.exe", f"/select,{target}"], "select"
        return ["explorer.exe", str(target)], "open"
    if platform == "darwin":
        if target.is_file():
            return ["open", "-R", str(target)], "select"
        return ["open", str(target)], "open"
    destination = target if target.is_dir() else target.parent
    return ["xdg-open", str(destination)], "open"


def reveal_in_file_manager(path: str | os.PathLike[str]) -> dict[str, Any]:
    target = _clean_path(path, "reveal")
    command, mode = reveal_command(target)
    subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=(os.name != "nt"),
    )
    return {"ok": True, "path": str(target), "mode": mode}
