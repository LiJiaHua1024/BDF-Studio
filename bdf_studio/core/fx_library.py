"""Local shared FX-library state and saved insert-chain presets.

User presets live under the workstation data directory so they can be shared across projects.
"""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .models import EffectInstance, Project, new_id
from .platform_utils import (
    _WINDOWS_RESERVED_NAMES,
    atomic_write_text,
    exclusive_file_lock,
    read_text_shared,
)

EFFECT_TYPES = ("eq3", "vocal_compressor", "studio_reverb", "vocal_deesser", "vocal_eq", "master_limiter")
BUILTIN_EFFECTS = [
    {"key": "eq3", "name": "EQ 3", "vendor": "BDF Studio", "category": "EQ"},
    {"key": "vocal_compressor", "name": "Vocal Comp", "vendor": "BDF Studio", "category": "Dynamics"},
    {"key": "studio_reverb", "name": "Studio Reverb", "vendor": "BDF Studio", "category": "Reverb"},
    {"key": "vocal_deesser", "name": "De-Esser", "vendor": "BDF Studio", "category": "Dynamics"},
    {"key": "vocal_eq", "name": "Vocal EQ", "vendor": "BDF Studio", "category": "EQ"},
    {"key": "master_limiter", "name": "Master Limiter", "vendor": "BDF Studio", "category": "Dynamics"},
]


def _effect(kind: str) -> EffectInstance:
    return EffectInstance(type=kind)  # type: ignore[arg-type]


def _premade_effect(kind: str, patch: dict[str, Any] | None = None) -> dict[str, Any]:
    effect = _effect(kind)
    if patch:
        data = effect.model_dump(mode="json")
        for field, values in patch.items():
            if field in {"active", "bypassed"}:
                data[field] = values
            elif isinstance(data.get(field), dict) and isinstance(values, dict):
                data[field].update(values)
        effect = EffectInstance.model_validate(data)
    return effect.model_dump(mode="json")


def premade_chain_presets() -> list[dict[str, Any]]:
    """Built-in BDF Studio starting-point insert chains."""
    return [
        {
            "id": "bdf_vocal_cleanup",
            "name": "Vocal Cleanup",
            "vendor": "BDF Studio",
            "source": "bdf_studio",
            "description": "Balanced starter chain: controlled sibilance into gentle compression and presence EQ.",
            "effects": [
                _premade_effect("vocal_deesser", {"vocal_deesser": {"threshold_db": -32.0, "frequency_hz": 6200.0}}),
                _premade_effect("vocal_compressor", {"vocal_compressor": {"threshold_db": -22.0, "ratio": 2.5, "makeup_db": 1.5}}),
                _premade_effect("eq3", {"eq3": {"high": {"frequency_hz": 7200.0, "gain_db": 1.5, "q": 0.707}}}),
            ],
        },
        {
            "id": "bdf_vocal_space",
            "name": "Vocal Space",
            "vendor": "BDF Studio",
            "source": "bdf_studio",
            "description": "Balanced starter chain: vocal control before a restrained hall space.",
            "effects": [
                _premade_effect("vocal_deesser"),
                _premade_effect("vocal_compressor", {"vocal_compressor": {"threshold_db": -20.0, "ratio": 3.0}}),
                _premade_effect("studio_reverb", {"studio_reverb": {"preset": "hall", "wet_percent": 24.0}}),
            ],
        },
        {
            "id": "bdf_backing_glue",
            "name": "Backing Vocal Glue",
            "vendor": "BDF Studio",
            "source": "bdf_studio",
            "description": "Balanced starter chain: backing-vocal EQ with glue compression and a small room.",
            "effects": [
                _premade_effect("vocal_eq", {"vocal_eq": {"preset": "backing"}}),
                _premade_effect("vocal_compressor", {"vocal_compressor": {"threshold_db": -24.0, "ratio": 2.0}}),
                _premade_effect("studio_reverb", {"studio_reverb": {"preset": "room", "wet_percent": 16.0}}),
            ],
        },
        {
            "id": "bdf_master_safety",
            "name": "Master Safety",
            "vendor": "BDF Studio",
            "source": "bdf_studio",
            "description": "Balanced starter chain: transparent hard-ceiling protection for a master bus.",
            "effects": [_premade_effect("master_limiter", {"master_limiter": {"gain_db": 0.0, "ceiling_db": -0.3}})],
        },
        {
            "id": "bdf_vocal_polish",
            "name": "Vocal Polish",
            "vendor": "BDF Studio",
            "source": "bdf_studio",
            "description": "Balanced starter chain: gentle vocal presence, de-essing, compression, and subtle room ambiance.",
            "effects": [
                _premade_effect("vocal_eq", {"vocal_eq": {"preset": "lead"}}),
                _premade_effect("vocal_deesser", {"vocal_deesser": {"threshold_db": -30.0, "frequency_hz": 6500.0}}),
                _premade_effect("vocal_compressor", {"vocal_compressor": {"threshold_db": -20.0, "ratio": 2.8, "makeup_db": 2.0}}),
                _premade_effect("studio_reverb", {"studio_reverb": {"preset": "room", "wet_percent": 14.0}}),
            ],
        },
    ]


def validate_effect_key(kind: str) -> str:
    value = str(kind or "").strip()
    if value not in EFFECT_TYPES:
        raise ValueError("unsupported built-in effect type: " + (value or "<empty>"))
    return value


def validate_chain_effects(raw: Iterable[dict[str, Any]]) -> list[EffectInstance]:
    effects = [EffectInstance.model_validate(item) for item in raw]
    if not 1 <= len(effects) <= 24:
        raise ValueError("FX chain presets require 1-24 effects")
    return effects


def clone_effects_fresh_ids(effects: Iterable[EffectInstance | dict[str, Any]]) -> list[EffectInstance]:
    cloned = []
    for item in effects:
        effect = item if isinstance(item, EffectInstance) else EffectInstance.model_validate(item)
        data = effect.model_dump(mode="json")
        data["id"] = new_id("fx")
        cloned.append(EffectInstance.model_validate(data))
    return cloned


def validate_chain_name(name: str) -> str:
    value = str(name or "").strip()
    if not value or len(value) > 80:
        raise ValueError("FX chain name is required and must be 80 characters or fewer")
    return value


def library_root(data_root: Path) -> Path:
    root = Path(data_root) / "fx_library"
    (root / "chains").mkdir(parents=True, exist_ok=True)
    return root


def state_path(root: Path) -> Path:
    return Path(root) / "state.json"


_ROOT_LOCK_GUARD = threading.Lock()
_ROOT_LOCKS: dict[Path, threading.RLock] = {}
_THREAD_LOCK_STATE = threading.local()


@contextmanager
def _lock_for_root(root: Path) -> Iterator[None]:
    resolved = Path(root).resolve(strict=False)
    with _ROOT_LOCK_GUARD:
        lock = _ROOT_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _ROOT_LOCKS[resolved] = lock
    depths: dict[Path, int] | None = getattr(_THREAD_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _THREAD_LOCK_STATE.depths = depths
    with lock:
        depth = depths.get(resolved, 0)
        if depth == 0:
            with exclusive_file_lock(resolved / ".fx_library.lock"):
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


def _atomic_json(path: Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2))


def load_state(root: Path) -> dict[str, Any]:
    with _lock_for_root(root):
        path = state_path(root)
        if not path.exists():
            return {"likes": [], "recent": []}
        try:
            raw = json.loads(read_text_shared(path, encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"fx library state is unreadable or corrupt: {path.name}") from exc
        if not isinstance(raw, dict):
            raise ValueError(f"fx library state is corrupt: expected an object in {path.name}")
        likes = [validate_effect_key(item) for item in raw.get("likes", []) if item in EFFECT_TYPES]
        recent = []
        for item in raw.get("recent", []):
            if isinstance(item, dict) and item.get("key") in EFFECT_TYPES:
                try:
                    at = float(item.get("at", 0.0))
                except Exception:
                    at = 0.0
                recent.append({"key": item["key"], "at": at})
        return {"likes": likes[:64], "recent": recent[:24]}


def save_state(root: Path, state: dict[str, Any]) -> None:
    with _lock_for_root(root):
        _atomic_json(state_path(root), state)


def set_effect_like(root: Path, kind: str, liked: bool) -> dict[str, Any]:
    key = validate_effect_key(kind)
    with _lock_for_root(root):
        state = load_state(root)
        likes = [item for item in state["likes"] if item != key]
        if liked:
            likes.append(key)
        state["likes"] = likes
        save_state(root, state)
        return state


def record_effect_use(root: Path, kind: str) -> dict[str, Any]:
    key = validate_effect_key(kind)
    with _lock_for_root(root):
        state = load_state(root)
        state["recent"] = [{"key": key, "at": time.time()}] + [item for item in state["recent"] if item.get("key") != key]
        state["recent"] = state["recent"][:12]
        save_state(root, state)
        return state


def _safe_chain_id(value: str) -> str:
    raw = str(value)
    safe = "".join(ch for ch in raw if ch.isalnum() or ch in {"_", "-"})
    if not safe or safe != raw or safe.upper() in _WINDOWS_RESERVED_NAMES:
        raise KeyError("FX chain preset not found")
    return safe


def user_chain_path(root: Path, chain_id: str) -> Path:
    return Path(root) / "chains" / f"{_safe_chain_id(chain_id)}.json"


def list_user_chains(root: Path) -> list[dict[str, Any]]:
    with _lock_for_root(root):
        chains = []
        for path in sorted((Path(root) / "chains").glob("*.json")):
            try:
                raw = json.loads(read_text_shared(path, encoding="utf-8"))
                effects = validate_chain_effects(raw.get("effects", []))
                chains.append({
                    "id": raw.get("id") or path.stem,
                    "name": validate_chain_name(raw.get("name", "")),
                    "vendor": "User",
                    "source": "user",
                    "created_at": float(raw.get("created_at", path.stat().st_mtime)),
                    "updated_at": float(raw.get("updated_at", path.stat().st_mtime)),
                    "effects": [effect.model_dump(mode="json") for effect in effects],
                })
            except Exception:
                continue
        chains.sort(key=lambda item: -(item.get("updated_at") or 0))
        return chains


def save_user_chain(root: Path, name: str, effects: Iterable[dict[str, Any]]) -> dict[str, Any]:
    parsed = validate_chain_effects(effects)
    validated_name = validate_chain_name(name)
    with _lock_for_root(root):
        if len(list_user_chains(root)) >= 100:
            raise ValueError("FX chain library is limited to 100 user presets")
        now = time.time()
        chain = {
            "id": new_id("fxchain"),
            "name": validated_name,
            "vendor": "User",
            "source": "user",
            "created_at": now,
            "updated_at": now,
            "effects": [effect.model_dump(mode="json") for effect in parsed],
        }
        _atomic_json(user_chain_path(root, chain["id"]), chain)
        return chain


def get_chain_preset(root: Path, chain_id: str) -> dict[str, Any]:
    safe = _safe_chain_id(chain_id)
    for chain in premade_chain_presets():
        if chain["id"] == safe:
            return chain
    with _lock_for_root(root):
        path = user_chain_path(root, safe)
        if not path.exists():
            raise KeyError("FX chain preset not found")
        for chain in list_user_chains(root):
            if chain["id"] == safe:
                return chain
    raise KeyError("FX chain preset not found")


def rename_user_chain(root: Path, chain_id: str, name: str) -> dict[str, Any]:
    with _lock_for_root(root):
        chain = get_chain_preset(root, chain_id)
        if chain.get("source") != "user":
            raise ValueError("premade BDF Studio FX chains cannot be renamed")
        chain = dict(chain)
        chain["name"] = validate_chain_name(name)
        chain["updated_at"] = time.time()
        _atomic_json(user_chain_path(root, chain["id"]), chain)
        return chain


def delete_user_chain(root: Path, chain_id: str) -> None:
    with _lock_for_root(root):
        chain = get_chain_preset(root, chain_id)
        if chain.get("source") != "user":
            raise ValueError("premade BDF Studio FX chains cannot be deleted")
        user_chain_path(root, chain["id"]).unlink(missing_ok=True)


def library_payload(root: Path) -> dict[str, Any]:
    with _lock_for_root(root):
        state = load_state(root)
        return {
            "effects": BUILTIN_EFFECTS,
            "likes": state["likes"],
            "recent": state["recent"],
            "chains": premade_chain_presets() + list_user_chains(root),
            "truth": "Built-in BDF Studio FX processors and starter insert chains.",
            "path": str(Path(root).resolve()),
        }


def _target_effects(project: Project, target: str | None) -> list[EffectInstance]:
    if target in {None, "master"}:
        return project.master_effects
    target_id = str(target)
    try:
        return project.track(target_id).effects
    except KeyError:
        return project.bus(target_id).effects


def apply_chain_to_project(project: Project, target: str | None, chain_id: str, root: Path) -> list[EffectInstance]:
    preset = get_chain_preset(root, chain_id)
    additions = clone_effects_fresh_ids(preset["effects"])
    _target_effects(project, target).extend(additions)
    return additions


def chain_for_target(project: Project, target: str | None) -> list[EffectInstance]:
    return list(_target_effects(project, target))
