"""Optional native VST3/AU plug-in host abstraction.

Production hosting uses the optional ``pedalboard`` dependency. The module is safe to
import without that dependency; only scanning, inspection, or rendering requires it.
``BDF_STUDIO_CI_PLUGIN_FIXTURE=1`` activates a tiny deterministic fixture host for CI
orchestration tests and is explicitly reported as non-production evidence.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import platform
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from bdf_studio.core.models import ExternalPluginSettings
from bdf_studio.core.platform_utils import atomic_write_text, env_get

FIXTURE_ENV = "BDF_STUDIO_CI_PLUGIN_FIXTURE"
PLUGIN_PATHS_ENV = "BDF_STUDIO_PLUGIN_PATHS"
INSTALL_HINT = 'pip install -e ".[plugins]"'
MAX_SCAN_DEPTH = 5
MAX_SCAN_VISITED = 6000
MAX_SCAN_PLUGINS = 64
PLUGIN_TAIL_MAX_SECONDS = 10.0
PLUGIN_TAIL_CHUNK_SECONDS = 0.5
SCAN_LOCK = threading.Lock()
MAX_INSPECT_METADATA_BYTES = 8 * 1024 * 1024


class PluginHostError(ValueError):
    """Base error for actionable native plug-in host failures."""


class PluginHostUnavailableError(PluginHostError):
    """The optional pedalboard host dependency is not installed or importable."""


def fixture_enabled() -> bool:
    return env_get(FIXTURE_ENV) == "1"


class _FixtureParameter:
    def __init__(
        self,
        name: str = "Gain",
        python_name: str = "gain",
        minimum: float = 0.0,
        maximum: float = 2.0,
        step_size: float = 0.01,
        parameter_type=float,
        units: str = "x",
        discrete: bool = False,
        boolean: bool = False,
        valid_values: list[Any] | None = None,
        default_raw_value: float = 0.25,
    ):
        self.name = name
        self.python_name = python_name
        self.min_value = minimum
        self.max_value = maximum
        self.step_size = step_size
        self.approximate_step_size = None
        self.num_steps = len(valid_values or []) if discrete else 0
        self.type = parameter_type
        self.units = units
        self.label = units
        self.is_discrete = discrete
        self.is_boolean = boolean
        self.valid_values = list(valid_values or [])
        self.range = (minimum, maximum, step_size)
        self.default_raw_value = default_raw_value
        self.raw_value = default_raw_value


def _fixture_parameters() -> dict[str, _FixtureParameter]:
    return {
        "gain": _FixtureParameter(),
        "mode": _FixtureParameter(
            name="Mode",
            python_name="mode",
            minimum=0.0,
            maximum=1.0,
            step_size=1.0,
            parameter_type=str,
            units="",
            discrete=True,
            valid_values=["low", "high"],
            default_raw_value=0.0,
        ),
        "enabled": _FixtureParameter(
            name="Enabled",
            python_name="enabled",
            minimum=0.0,
            maximum=1.0,
            step_size=1.0,
            parameter_type=bool,
            units="",
            boolean=True,
            valid_values=[False, True],
            default_raw_value=1.0,
        ),
    }


class _FixturePlugin:
    def __init__(self, path: str, parameter_values: dict[str, Any] | None = None, plugin_name: str | None = None):
        name = plugin_name or Path(path).name
        if name in {"BDF Studio Test Gain.vst3", "Bundle Gain"}:
            self.name = "BDF Studio Test Gain" if name.endswith(".vst3") else "Bundle Gain"
            self.is_effect = True
            self.is_instrument = False
            self.gain = 0.5
            self.mode = "low"
            self.enabled = True
            self.parameters = _fixture_parameters()
        elif name in {"BDF Studio Test Instrument.vst3", "Bundle Instrument"}:
            self.name = "BDF Studio Test Instrument" if name.endswith(".vst3") else "Bundle Instrument"
            self.is_effect = False
            self.is_instrument = True
            self.gain = 0.5
            self.mode = "low"
            self.enabled = True
            self.parameters = _fixture_parameters()
        else:
            raise ValueError("CI fixture recognizes only the explicitly named BDF Studio test plugins")
        self.manufacturer_name = "BDF Studio CI Fixture"
        self.category = "Fixture"
        self.version = "1.0"
        for key, value in (parameter_values or {}).items():
            if key in self.parameters:
                setattr(self, key, value)

    def process(self, input_array, sample_rate: float, buffer_size: int = 8192, reset: bool = True):
        if not self.is_effect:
            raise ValueError("CI fixture instrument requires MIDI routing and cannot process audio inserts")
        data = np.asarray(input_array, dtype=np.float32)
        output = data * (float(self.gain) if bool(self.enabled) else 1.0)
        # In its explicit high mode the deterministic fixture emits a tiny bounded
        # tail in the first silence flush, letting CI prove host tail preservation.
        if self.mode == "high" and not reset and data.size and float(np.max(np.abs(data))) == 0.0 and not getattr(self, "_fixture_tail_emitted", False):
            emit = min(32, output.shape[1])
            output[:, :emit] += np.float32(0.1)
            self._fixture_tail_emitted = True
        return output


class _FixtureVST3Plugin:
    @staticmethod
    def get_plugin_names_for_file(path: str) -> list[str]:
        if Path(path).name == "BDF Studio Test Bundle.vst3":
            return ["Bundle Gain", "Bundle Instrument"]
        return []


class _FixtureHostModule:
    __version__ = "ci-fixture"
    VST3Plugin = _FixtureVST3Plugin

    @staticmethod
    def load_plugin(path: str, parameter_values: dict[str, Any] | None = None, plugin_name: str | None = None, initialization_timeout: float = 10.0):
        return _FixturePlugin(path, parameter_values, plugin_name)


def _import_host_module():
    """Import pedalboard lazily, or return the explicitly gated CI fixture host."""
    if fixture_enabled():
        return _FixtureHostModule
    try:
        return importlib.import_module("pedalboard")
    except ModuleNotFoundError as exc:
        if exc.name == "pedalboard":
            return None
        raise


def _require_host_module():
    try:
        host = _import_host_module()
    except Exception as exc:
        raise PluginHostUnavailableError(
            "optional native plugin host pedalboard is installed but not importable; repair or reinstall it with "
            f"{INSTALL_HINT} before scanning or rendering external plugins ({type(exc).__name__}: {exc})"
        ) from exc
    if host is None:
        raise PluginHostUnavailableError(
            "optional native plugin host pedalboard is not installed; install it with "
            f"{INSTALL_HINT} before scanning or rendering external plugins"
        )
    return host


def standard_plugin_directories() -> list[dict[str, Any]]:
    home = Path.home()
    directories: list[Path] = []
    if sys.platform == "darwin":
        directories.extend([
            home / "Library" / "Audio" / "Plug-Ins" / "VST3",
            Path("/Library/Audio/Plug-Ins/VST3"),
            home / "Library" / "Audio" / "Plug-Ins" / "Components",
            Path("/Library/Audio/Plug-Ins/Components"),
        ])
    elif sys.platform.startswith("win"):
        program_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        common_files = os.environ.get("COMMONPROGRAMFILES", str(Path(program_files) / "Common Files"))
        directories.append(Path(common_files) / "VST3")
    else:
        directories.extend([
            home / ".vst3",
            Path("/usr/lib/vst3"),
            Path("/usr/lib64/vst3"),
            Path("/usr/local/lib/vst3"),
        ])
    result = []
    seen = set()
    for directory in directories:
        key = str(directory)
        if key in seen:
            continue
        seen.add(key)
        result.append({"path": key, "exists": directory.is_dir(), "source": "standard"})
    return result


def plugin_capabilities() -> dict[str, Any]:
    host_error = ""
    try:
        host = _import_host_module()
    except Exception as exc:
        host = None
        host_error = f"{type(exc).__name__}: {exc}"
    fixture = bool(host is not None and fixture_enabled())
    formats = []
    if host is None:
        formats.append("vst3")
        if sys.platform == "darwin":
            formats.append("audio_unit")
    else:
        if getattr(host, "VST3Plugin", None) is not None:
            formats.append("vst3")
        if sys.platform == "darwin" and getattr(host, "AudioUnitPlugin", None) is not None:
            formats.append("audio_unit")
    if host is not None and not formats and not host_error:
        host_error = "pedalboard imported, but this platform/build exposes no supported VST3/AU plugin loader"
    return {
        "host": "pedalboard",
        "available": bool(host is not None and formats),
        "version": getattr(host, "__version__", None) if host is not None else None,
        "fixture": fixture,
        "host_error": host_error,
        "install_hint": INSTALL_HINT,
        "formats": formats,
        "supports_effects": True,
        "supports_instruments": True,
        "instrument_insert_support": False,
        "scan_environment_variable": PLUGIN_PATHS_ENV,
        "standard_directories": standard_plugin_directories(),
        "limitations": [
            "Realtime WebAudio playback cannot execute native VST3/AU code; external inserts are honestly bypassed in live preview, rendered by Freeze/offline export, and kept editable downstream by Bounce.",
            "M5.1 mounts effect plugins only; discovered instruments are typed but rejected until instrument-track MIDI routing exists.",
            "Native plugin editor windows, native preset blobs, parameter automation, VST2/CLAP/AAX, and ACE Bridge synchronization are outside M5.1.",
            "Native plugins are third-party machine code; scanner inspection is isolated per candidate, but rendering inside the Python process cannot be a complete malicious-code sandbox.",
            "Some third-party plugins are fragile outside their preferred main/threading environment; pedalboard/BDF Studio surface load or processing failures honestly rather than guaranteeing proprietary-plugin compatibility.",
            "Pedalboard normalizes plugin-reported latency inside each render where possible, but BDF Studio does not independently verify or correct misreported/dynamic latency across parallel bus/master routing in M5.1; tails remain bounded.",
            "Offline rendering flushes bounded silence (at most BDF_STUDIO_PLUGIN_TAIL_SECONDS, default 10s) to capture plugin latency/tails; longer self-oscillating tails are honestly truncated rather than infinite.",
        ] + (["The currently active host is the explicit CI fixture, not production plugin evidence."] if fixture else []),
    }


def validate_scan_directory(value: str | Path) -> Path:
    raw = str(value or "").strip()
    if not raw or len(raw) > 1024 or "\x00" in raw or "://" in raw:
        raise ValueError("plugin scan directory must be a bounded local filesystem path")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise ValueError("plugin scan directory must be absolute")
    if not candidate.exists():
        raise ValueError(f"plugin scan directory does not exist: {candidate}")
    if not candidate.is_dir():
        raise ValueError(f"plugin scan path is not a directory: {candidate}")
    resolved = candidate.resolve()
    home = Path.home().resolve()
    critical = {
        Path(resolved.anchor), Path("/etc"), Path("/bin"), Path("/sbin"), Path("/usr"), Path("/var"), Path("/home"),
        Path("/Users"), Path("/System"), Path("/Windows"), Path("/boot"), Path("/root"), Path("/proc"), Path("/sys"), Path("/dev"),
    }
    if sys.platform.startswith("win"):
        for variable in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "CommonProgramFiles"):
            raw_system_path = os.environ.get(variable)
            if raw_system_path:
                critical.add(Path(raw_system_path))
    if resolved == home or resolved in critical:
        raise ValueError(f"refusing overly broad plugin scan directory: {resolved}")
    return resolved


def _format_for_path(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix == ".vst3":
        return "vst3"
    if suffix in {".component", ".appex"}:
        return "audio_unit"
    return None


def _windows_vst3_arch_order() -> tuple[str, ...]:
    machine = (platform.machine() or os.environ.get("PROCESSOR_ARCHITECTURE") or "").strip().lower()
    if "arm64" in machine or "aarch64" in machine:
        return ("arm64-win", "x86_64-win", "x86-win")
    if struct.calcsize("P") == 8 or machine in {"amd64", "x86_64", "x64"}:
        return ("x86_64-win", "x86-win")
    return ("x86-win",)


def _expand_vst3_bundle_candidates(path: Path) -> list[Path]:
    """Expand a Windows Steinberg VST3 3.6.10+ bundle dir to its inner ``Contents/<arch>-win/*.vst3`` binary."""
    if not sys.platform.startswith("win") or path.suffix.lower() != ".vst3" or not path.is_dir():
        return [path]
    if path.is_symlink():
        return []
    contents = path / "Contents"
    if contents.is_symlink() or not contents.is_dir():
        return [path]
    try:
        bundle_root = path.resolve()
        if not contents.resolve().is_relative_to(bundle_root):
            return [path]
    except OSError:
        return [path]
    for arch in _windows_vst3_arch_order():
        arch_dir = contents / arch
        if arch_dir.is_symlink() or not arch_dir.is_dir():
            continue
        try:
            if not arch_dir.resolve().is_relative_to(bundle_root):
                continue
            entries = sorted(arch_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        binaries: list[Path] = []
        for entry in entries:
            if entry.is_symlink() or not entry.is_file() or _format_for_path(entry) != "vst3":
                continue
            try:
                if not entry.resolve().is_relative_to(bundle_root):
                    continue
            except OSError:
                continue
            binaries.append(entry)
        if binaries:
            return binaries
    return [path]


def _strip_plugin_host_error_prefix(message: str) -> str:
    text = str(message or "").strip()
    while text.startswith("PluginHostError:"):
        text = text[len("PluginHostError:"):].strip()
    return text


_HOST_INTERNAL_PARAMETER_NAMES = frozenset({"buffer_size_frames", "sample_rate_frames"})


def iter_plugin_candidates(root: Path, max_depth: int = MAX_SCAN_DEPTH, max_visited: int = MAX_SCAN_VISITED, max_candidates: int = MAX_SCAN_PLUGINS):
    """Yield bounded non-symlink VST3/AU candidates below a validated directory."""
    if _format_for_path(root):
        for resolved in _expand_vst3_bundle_candidates(root)[:max(0, max_candidates)]:
            yield resolved
        return
    visited = 0
    found = 0
    root_depth = len(root.parts)
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        current_path = Path(current)
        depth = len(current_path.parts) - root_depth
        visited += 1
        if visited > max_visited or found >= max_candidates:
            dirnames[:] = []
            continue
        kept_dirs = []
        for dirname in sorted(dirnames):
            if found >= max_candidates:
                break
            child = current_path / dirname
            visited += 1
            if child.is_symlink():
                continue
            if _format_for_path(child):
                for resolved in _expand_vst3_bundle_candidates(child):
                    if found >= max_candidates:
                        break
                    found += 1
                    yield resolved
                continue
            if depth + 1 <= max_depth and visited <= max_visited:
                kept_dirs.append(dirname)
        dirnames[:] = kept_dirs
        for filename in sorted(filenames):
            if found >= max_candidates:
                break
            child = current_path / filename
            visited += 1
            if child.is_symlink() or not _format_for_path(child):
                continue
            found += 1
            yield child
            if found >= max_candidates:
                break


def _scalar(value: Any) -> float | int | bool | str | None:
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value[:256]
    return None


def _parameter_metadata(plugin: Any) -> tuple[list[dict[str, Any]], list[str]]:
    metadata = []
    errors = []
    raw_parameters = getattr(plugin, "parameters", {}) or {}
    if hasattr(raw_parameters, "items"):
        parameter_items = list(raw_parameters.items())
    else:
        parameter_items = []
        used_names = set()
        for index, parameter in enumerate(list(raw_parameters)):
            base_name = str(getattr(parameter, "python_name", None) or getattr(parameter, "name", None) or f"parameter_{index}").strip() or f"parameter_{index}"
            python_name = base_name
            suffix = 2
            while python_name in used_names:
                python_name = f"{base_name}_{suffix}"
                suffix += 1
            used_names.add(python_name)
            parameter_items.append((python_name, parameter))
    for python_name, parameter in parameter_items[:512]:
        if str(python_name).strip().lower() in _HOST_INTERNAL_PARAMETER_NAMES:
            continue
        try:
            minimum = _scalar(getattr(parameter, "min_value", None))
            maximum = _scalar(getattr(parameter, "max_value", None))
            raw_step = getattr(parameter, "step_size", None)
            if raw_step is None:
                raw_step = getattr(parameter, "approximate_step_size", None)
            step_size = _scalar(raw_step)
            parameter_type = getattr(parameter, "type", float)
            boolean = bool(getattr(parameter, "is_boolean", False) or parameter_type is bool)
            valid_values = list(getattr(parameter, "valid_values", []) or [])
            discrete = bool(getattr(parameter, "is_discrete", False))
            if discrete and not boolean and parameter_type is not str and len(valid_values) > 128:
                discrete = False
            keep_options = boolean or discrete
            if keep_options and len(valid_values) > 128:
                errors.append(f"{python_name}: discrete option metadata exceeded the 128-entry persistence limit; closed options omitted")
            options = [str(item)[:256] for item in valid_values[:128]] if keep_options and len(valid_values) <= 128 else []
            if parameter_type is bool or boolean:
                kind = "boolean"
            elif parameter_type is str:
                kind = "string"
            else:
                kind = "number"
            try:
                current_value = getattr(plugin, python_name)
                default_value = bool(current_value) if boolean else _scalar(current_value)
            except Exception:
                default_value = None
            raw_default = _scalar(getattr(parameter, "default_raw_value", None))
            metadata.append({
                "name": str(python_name),
                "label": str(getattr(parameter, "name", "") or python_name)[:128],
                "units": str(getattr(parameter, "units", None) or getattr(parameter, "label", "") or "")[:64],
                "minimum": float(minimum) if isinstance(minimum, (int, float)) and not isinstance(minimum, bool) else None,
                "maximum": float(maximum) if isinstance(maximum, (int, float)) and not isinstance(maximum, bool) else None,
                "default_value": default_value,
                "default_raw_value": float(raw_default) if isinstance(raw_default, (int, float)) and not isinstance(raw_default, bool) else None,
                "step_size": float(step_size) if isinstance(step_size, (int, float)) and not isinstance(step_size, bool) else None,
                "discrete": discrete,
                "boolean": boolean,
                "type": kind,
                "options": options,
            })
        except Exception as exc:
            errors.append(f"{python_name}: {type(exc).__name__}: {exc}")
    return metadata[:512], errors


def _validated_existing_plugin_path(path: str | Path) -> tuple[Path, str]:
    raw = str(path or "").strip()
    if not raw or len(raw) > 1024 or "\x00" in raw or "://" in raw:
        raise PluginHostError("external plugin path must be a bounded local filesystem path")
    plugin_path = Path(raw).expanduser()
    if not plugin_path.exists():
        raise PluginHostError(f"external plugin path does not exist: {plugin_path}")
    plugin_format = _format_for_path(plugin_path)
    if plugin_format is None:
        raise PluginHostError(f"unsupported external plugin format for {plugin_path}; VST3/AU only")
    if plugin_format == "audio_unit" and sys.platform != "darwin" and not fixture_enabled():
        raise PluginHostError("Audio Unit plugins can only be loaded on macOS")
    return plugin_path, plugin_format


def _validate_positive_timeout(value: float, name: str = "timeout") -> float:
    timeout_val = float(value)
    if not math.isfinite(timeout_val) or timeout_val <= 0.0:
        raise ValueError(f"{name} must be finite and positive")
    return timeout_val


def _load_plugin_instance(host: Any, plugin_path: Path, timeout: float, plugin_name: str | None = None) -> Any:
    timeout_val = _validate_positive_timeout(timeout, "timeout")
    kwargs: dict[str, Any] = {"initialization_timeout": max(0.1, timeout_val)}
    if plugin_name:
        kwargs["plugin_name"] = plugin_name
    try:
        return host.load_plugin(str(plugin_path), **kwargs)
    except Exception as exc:
        label = f" ({plugin_name})" if plugin_name else ""
        raise PluginHostError(f"failed to load external plugin {plugin_path}{label}: {type(exc).__name__}: {exc}") from exc


def _plugin_names_for_file(host: Any, plugin_path: Path, plugin_format: str) -> list[str]:
    class_name = "VST3Plugin" if plugin_format == "vst3" else "AudioUnitPlugin"
    plugin_class = getattr(host, class_name, None)
    probe = getattr(plugin_class, "get_plugin_names_for_file", None) if plugin_class is not None else None
    if probe is None:
        return []
    try:
        return [str(item) for item in list(probe(str(plugin_path))) if str(item).strip()][:64]
    except Exception:
        return []


def _descriptor_for_plugin(plugin: Any, plugin_path: Path, plugin_format: str, plugin_name: str = "") -> dict[str, Any]:
    is_effect = bool(getattr(plugin, "is_effect", False))
    is_instrument = bool(getattr(plugin, "is_instrument", False))
    kind = "effect" if is_effect else "instrument" if is_instrument else "unknown"
    parameters, parameter_errors = _parameter_metadata(plugin)
    resolved = str(plugin_path.resolve())
    digest = hashlib.sha256(f"{resolved}\x00{plugin_name}".encode("utf-8", errors="replace")).hexdigest()[:20]
    return {
        "id": f"plugin_{digest}",
        "path": resolved,
        "format": plugin_format,
        "name": str(getattr(plugin, "name", None) or plugin_name or plugin_path.stem)[:256],
        "plugin_name": plugin_name,
        "kind": kind,
        "vendor": str(getattr(plugin, "manufacturer_name", "") or "")[:256],
        "category": str(getattr(plugin, "category", "") or "")[:128],
        "version": str(getattr(plugin, "version", "") or "")[:128],
        "parameters": parameters,
        "parameter_errors": parameter_errors,
    }


def inspect_plugins_in_file(path: str | Path, timeout: float = 10.0, plugin_name: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Load plug-in(s) in this process and return descriptors plus nonfatal item errors."""
    plugin_path, plugin_format = _validated_existing_plugin_path(path)
    host = _require_host_module()
    requested = str(plugin_name or "").strip()
    if requested:
        plugin = _load_plugin_instance(host, plugin_path, timeout, requested)
        return [_descriptor_for_plugin(plugin, plugin_path, plugin_format, requested)], []
    names = _plugin_names_for_file(host, plugin_path, plugin_format)
    if len(names) <= 1:
        selected = names[0] if names else ""
        plugin = _load_plugin_instance(host, plugin_path, timeout, selected or None)
        return [_descriptor_for_plugin(plugin, plugin_path, plugin_format, selected)], []
    descriptors = []
    errors = []
    for name in names[:64]:
        try:
            plugin = _load_plugin_instance(host, plugin_path, timeout, name)
            descriptors.append(_descriptor_for_plugin(plugin, plugin_path, plugin_format, name))
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    if descriptors:
        return descriptors, errors
    detail = errors[0] if errors else "no loadable plug-in names"
    raise PluginHostError(f"failed to load external plugin bundle {plugin_path}: {detail}")


def inspect_plugin_file(path: str | Path, timeout: float = 10.0) -> dict[str, Any]:
    """Load the first/only plug-in in a file and return its serializable descriptor."""
    descriptors, errors = inspect_plugins_in_file(path, timeout)
    descriptor = descriptors[0]
    if errors:
        descriptor = dict(descriptor)
        descriptor["parameter_errors"] = list(descriptor.get("parameter_errors") or []) + errors
    return descriptor


def _inspect_worker() -> int:
    if len(sys.argv) not in {4, 5} or sys.argv[1] != "--inspect-plugin-worker":
        return 2
    plugin_path = Path(sys.argv[2])
    output_path = Path(sys.argv[3])
    requested_name = sys.argv[4] if len(sys.argv) == 5 else ""
    try:
        plugins, item_errors = inspect_plugins_in_file(plugin_path, plugin_name=requested_name or None)
        payload = {"ok": True, "plugins": plugins, "item_errors": item_errors, "plugin": plugins[0]}
    except Exception as exc:
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    atomic_write_text(output_path, json.dumps(payload, ensure_ascii=False))
    return 0


def _sanitized_scan_descriptor(raw: Any, expected_path: str | Path) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PluginHostError("external plugin inspection returned a non-object descriptor")
    settings = settings_from_descriptor(raw)
    resolved_expected = str(Path(expected_path).resolve())
    if settings.path != resolved_expected:
        raise PluginHostError("external plugin inspection returned metadata for the wrong plugin path")
    expected_format = _format_for_path(Path(resolved_expected))
    if settings.format != expected_format:
        raise PluginHostError("external plugin inspection returned metadata for the wrong plugin format")
    digest = hashlib.sha256(f"{settings.path}\x00{settings.plugin_name}".encode("utf-8", errors="replace")).hexdigest()[:20]
    parameter_errors = []
    for item in list(raw.get("parameter_errors") or [])[:16]:
        parameter_errors.append(str(item)[:600])
    return {
        "id": f"plugin_{digest}",
        "path": settings.path,
        "format": settings.format,
        "name": settings.name,
        "plugin_name": settings.plugin_name,
        "kind": settings.kind,
        "vendor": settings.vendor,
        "category": settings.category,
        "version": settings.version,
        "parameters": [item.model_dump(mode="json") for item in settings.parameter_metadata],
        "parameter_errors": parameter_errors,
    }


def _run_inspection_worker(command: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    from bdf_studio.engines.processes import popen_kwargs, terminate_process_tree

    timeout_val = _validate_positive_timeout(timeout, "timeout")
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **popen_kwargs(),
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout_val)
    except BaseException:
        terminate_process_tree(process)
        try:
            process.communicate(timeout=0.5)
        except Exception:
            pass
        for stream_name in ("stdin", "stdout", "stderr"):
            stream = getattr(process, stream_name, None)
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        if process.poll() is None:
            try:
                process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def inspect_plugins_isolated(path: str | Path, timeout: float = 12.0, plugin_name: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Inspect plug-in(s) in a child Python process with a hard timeout.

    This limits crash/hang blast radius during scanning. It is not a complete security
    sandbox because native code inside the child can still perform arbitrary process
    actions; that limitation is surfaced in capabilities and documentation.
    """
    timeout_val = _validate_positive_timeout(timeout, "timeout")
    with tempfile.TemporaryDirectory(prefix="bdf-studio-plugin-inspect-") as temporary:
        output = Path(temporary) / "result.json"
        command = [sys.executable, "-m", "bdf_studio.engines.plugins", "--inspect-plugin-worker", str(path), str(output)]
        if plugin_name:
            command.append(str(plugin_name))
        try:
            completed = _run_inspection_worker(command, max(1.0, timeout_val))
        except subprocess.TimeoutExpired as exc:
            raise PluginHostError(f"external plugin inspection timed out after {timeout_val:.1f}s: {path}") from exc
        if not output.exists():
            detail = (completed.stderr or completed.stdout or "no worker result")[-600:]
            raise PluginHostError(f"external plugin inspection failed for {path}: {detail}")
        if output.stat().st_size > MAX_INSPECT_METADATA_BYTES:
            raise PluginHostError(f"external plugin inspection metadata exceeded the {MAX_INSPECT_METADATA_BYTES}-byte safety limit for {path}")
        try:
            payload = json.loads(output.read_text(encoding="utf-8"))
        except Exception as exc:
            raise PluginHostError(f"external plugin inspection returned invalid metadata for {path}") from exc
        if payload.get("ok"):
            raw_plugins = payload.get("plugins") or ([payload["plugin"]] if payload.get("plugin") else [])
            if not isinstance(raw_plugins, list) or len(raw_plugins) > 16:
                raise PluginHostError(f"external plugin inspection returned an invalid plugin list for {path}")
            plugins = [_sanitized_scan_descriptor(item, path) for item in raw_plugins]
            item_errors = [str(item)[:600] for item in list(payload.get("item_errors") or [])[:16]]
            return plugins, item_errors
        raise PluginHostError(_strip_plugin_host_error_prefix(str(payload.get("error") or f"external plugin inspection failed for {path}"))[:1200])


def inspect_plugin_isolated(path: str | Path, timeout: float = 12.0, plugin_name: str | None = None) -> dict[str, Any]:
    plugins, errors = inspect_plugins_isolated(path, timeout, plugin_name=plugin_name)
    if not plugins:
        raise PluginHostError(f"external plugin inspection found no loadable plugin: {path}")
    descriptor = plugins[0]
    if errors:
        descriptor = dict(descriptor)
        descriptor["parameter_errors"] = list(descriptor.get("parameter_errors") or []) + errors
    return descriptor


def configured_scan_directories() -> tuple[list[Path], list[dict[str, str]]]:
    directories: list[Path] = []
    errors: list[dict[str, str]] = []
    for item in standard_plugin_directories():
        path = Path(item["path"])
        if path.is_dir():
            try:
                directories.append(validate_scan_directory(path))
            except ValueError as exc:
                errors.append({"path": str(path), "error": str(exc)})
    extra = env_get(PLUGIN_PATHS_ENV, "") or ""
    for raw in [item.strip() for item in extra.split(os.pathsep) if item.strip()]:
        try:
            directories.append(validate_scan_directory(raw))
        except ValueError as exc:
            errors.append({"path": raw, "error": str(exc)})
    deduped = []
    seen = set()
    for directory in directories:
        key = str(directory)
        if key not in seen:
            seen.add(key)
            deduped.append(directory)
    return deduped, errors


def _scan_plugin_directories_impl(paths: list[str | Path] | None = None, *, timeout_per_plugin: float = 10.0, max_plugins: int = MAX_SCAN_PLUGINS, max_total_seconds: float = 60.0) -> dict[str, Any]:
    """Scan bounded directories and inspect candidates with isolated hard timeouts."""
    max_total_val = _validate_positive_timeout(max_total_seconds, "max_total_seconds")
    timeout_per_val = _validate_positive_timeout(timeout_per_plugin, "timeout_per_plugin")
    started = time.time()
    validation_errors: list[dict[str, str]] = []
    if paths is not None and len(paths) == 0:
        paths = None
    if paths is not None:
        if len(paths) > 12:
            raise ValueError("at most 12 plugin scan directories can be scanned in one request")
        directories = []
        for raw in paths:
            try:
                directories.append(validate_scan_directory(raw))
            except ValueError as exc:
                validation_errors.append({"path": str(raw), "error": str(exc)})
        if validation_errors:
            message = "; ".join(f"{item['path']}: {item['error']}" for item in validation_errors)
            raise ValueError(message)
    else:
        directories, validation_errors = configured_scan_directories()
    host = plugin_capabilities()
    candidates: list[Path] = []
    candidate_errors = list(validation_errors)
    truncated = False
    seen_candidates = set()
    for directory in directories:
        try:
            for candidate in iter_plugin_candidates(directory, max_candidates=max_plugins + 1):
                key = str(candidate.resolve())
                if key in seen_candidates:
                    continue
                if len(candidates) >= max_plugins:
                    truncated = True
                    break
                seen_candidates.add(key)
                candidates.append(candidate)
        except Exception as exc:
            candidate_errors.append({"path": str(directory), "error": f"{type(exc).__name__}: {exc}"})
        if truncated:
            break
    plugins = []
    errors = list(candidate_errors)
    if host["available"]:
        timed_out = False
        for candidate in candidates:
            elapsed = time.time() - started
            remaining = max_total_val - elapsed
            if remaining <= 0:
                timed_out = True
                errors.append({"path": str(candidate), "error": f"scan stopped after the {max_total_val:.1f}s total safety budget; narrow the folder and scan again"})
                continue
            if len(plugins) >= max_plugins:
                truncated = True
                errors.append({"path": str(candidate), "error": f"scan stopped at the {max_plugins}-plugin result safety limit; narrow the folder and scan again"})
                continue
            try:
                found, item_errors = inspect_plugins_isolated(candidate, timeout=min(timeout_per_val, max(1.0, remaining)))
                remaining_slots = max(0, max_plugins - len(plugins))
                if len(found) > remaining_slots:
                    truncated = True
                    errors.append({"path": str(candidate), "error": f"multi-plugin bundle exceeded the {max_plugins}-plugin result safety limit; some entries were omitted"})
                plugins.extend(found[:remaining_slots])
                for item_error in item_errors:
                    errors.append({"path": str(candidate), "error": item_error})
            except Exception as exc:
                errors.append({"path": str(candidate), "error": str(exc)})
    else:
        timed_out = False
    return {
        "host": host,
        "directories": [{"path": str(path), "exists": True} for path in directories],
        "plugins": plugins,
        "errors": errors,
        "candidate_count": len(candidates),
        "truncated": truncated or timed_out,
        "timed_out": timed_out,
        "elapsed_seconds": round(time.time() - started, 3),
    }


def scan_plugin_directories(paths: list[str | Path] | None = None, *, timeout_per_plugin: float = 10.0, max_plugins: int = MAX_SCAN_PLUGINS, max_total_seconds: float = 60.0) -> dict[str, Any]:
    if not SCAN_LOCK.acquire(blocking=False):
        raise ValueError("another external plugin scan is already in progress; wait for it to finish before scanning again")
    try:
        return _scan_plugin_directories_impl(paths, timeout_per_plugin=timeout_per_plugin, max_plugins=max_plugins, max_total_seconds=max_total_seconds)
    finally:
        SCAN_LOCK.release()


def settings_from_descriptor(descriptor: dict[str, Any]) -> ExternalPluginSettings:
    """Create a durable static insert snapshot from validated scan metadata."""
    metadata = descriptor.get("parameters") or []
    defaults = {}
    for parameter in metadata:
        if parameter.get("default_value") is not None:
            defaults[str(parameter["name"])] = parameter["default_value"]
    return ExternalPluginSettings(
        path=str(descriptor.get("path") or ""),
        format=str(descriptor.get("format") or ""),
        name=str(descriptor.get("name") or ""),
        plugin_name=str(descriptor.get("plugin_name") or ""),
        kind=str(descriptor.get("kind") or "unknown"),
        vendor=str(descriptor.get("vendor") or ""),
        category=str(descriptor.get("category") or ""),
        version=str(descriptor.get("version") or ""),
        parameters=defaults,
        parameter_metadata=metadata,
    )


def validate_parameter_updates(settings: ExternalPluginSettings, updates: Any) -> dict[str, float | int | bool | str]:
    if not isinstance(updates, dict):
        raise ValueError("plugin parameter patch must be an object")
    metadata = {item.name: item for item in settings.parameter_metadata}
    coerced: dict[str, float | int | bool | str] = {}
    for raw_name, raw_value in updates.items():
        name = str(raw_name)
        if name not in metadata:
            raise ValueError(f"unknown plugin parameter: {name}")
        parameter = metadata.get(name)
        value = raw_value
        if parameter and parameter.boolean:
            if isinstance(value, str):
                if value.lower() in {"true", "on", "1"}:
                    value = True
                elif value.lower() in {"false", "off", "0"}:
                    value = False
            if not isinstance(value, bool):
                raise ValueError(f"plugin parameter {name} must be boolean")
        elif parameter and (parameter.type == "string" or parameter.options and isinstance(value, str)):
            if not isinstance(value, str):
                raise ValueError(f"plugin parameter {name} must be a string option")
            if parameter.options and value not in parameter.options:
                raise ValueError(f"plugin parameter {name} must be one of its discrete options")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"plugin parameter {name} must be numeric")
            if not math.isfinite(float(value)):
                raise ValueError(f"plugin parameter {name} must be finite")
            value = float(value)
            if parameter and parameter.minimum is not None and value < parameter.minimum - 1e-9:
                raise ValueError(f"plugin parameter {name} is below its valid range")
            if parameter and parameter.maximum is not None and value > parameter.maximum + 1e-9:
                raise ValueError(f"plugin parameter {name} is above its valid range")
            if parameter and parameter.minimum is not None and parameter.maximum is not None:
                value = max(parameter.minimum, min(parameter.maximum, value))
            if parameter and parameter.discrete and parameter.options:
                numeric_options = []
                options_are_numeric = True
                for option in parameter.options:
                    try:
                        numeric_options.append(float(option))
                    except (TypeError, ValueError):
                        options_are_numeric = False
                        break
                if options_are_numeric and numeric_options and not any(abs(float(value) - option) <= 1e-9 for option in numeric_options):
                    raise ValueError(f"plugin parameter {name} must be one of its discrete numeric options")
        coerced[name] = value
    return coerced


def _normalize_channels_first(rendered: Any) -> np.ndarray:
    output = np.asarray(rendered, dtype=np.float32)
    if output.ndim == 1:
        output = output[None, :]
    if output.ndim != 2:
        raise PluginHostError(f"external plugin returned unsupported audio shape: {output.shape}")
    return output


_REMOTE_MODE_PROVIDER: Any = None


def set_remote_mode_provider(provider: Any) -> None:
    """Register server remote-mode predicate so plugin execution obeys runtime overrides."""
    global _REMOTE_MODE_PROVIDER
    _REMOTE_MODE_PROVIDER = provider


def _is_remote_plugin_execution_blocked() -> bool:
    if str(env_get("BDF_STUDIO_ALLOW_REMOTE_PLUGINS", "") or "").strip().lower() in {"1", "true", "yes"}:
        return False
    if callable(_REMOTE_MODE_PROVIDER):
        try:
            return bool(_REMOTE_MODE_PROVIDER())
        except Exception:
            pass
    host = str(env_get("BDF_STUDIO_HOST", "127.0.0.1") or "127.0.0.1").strip().lower().strip("[]")
    return host not in {"", "127.0.0.1", "localhost", "::1"}


def _process_external_plugin_in_process(
    effect,
    data: np.ndarray,
    sample_rate: int,
    *,
    preserve_tail: bool = False,
) -> np.ndarray:
    """In-process native/fixture plugin render helper (also executed inside isolated render workers)."""
    settings = effect.external_plugin
    if settings is None:
        raise PluginHostError("external plugin effect is missing its settings snapshot")
    if settings.kind != "effect":
        raise PluginHostError(f"external plugin {settings.name} is not an audio effect; instrument inserts are not supported in M5.1")
    host = _require_host_module()
    plugin_path, plugin_format = _validated_existing_plugin_path(settings.path)
    if plugin_format != settings.format:
        raise PluginHostError(f"external plugin path no longer matches its saved {settings.format} format: {plugin_path}")
    try:
        plugin = host.load_plugin(
            str(plugin_path),
            parameter_values=dict(settings.parameters),
            plugin_name=settings.plugin_name or None,
            initialization_timeout=8.0,
        )
    except Exception as exc:
        raise PluginHostError(f"failed to load external plugin {settings.name}: {type(exc).__name__}: {exc}") from exc
    if not bool(getattr(plugin, "is_effect", False)):
        raise PluginHostError(f"external plugin {settings.name} no longer reports audio-effect capability")
    if data.ndim == 1:
        data = data[:, None]
    if not len(data):
        return data.astype(np.float32, copy=False)
    input_channels = int(data.shape[1])
    channels_first = np.ascontiguousarray(data.T, dtype=np.float32)
    try:
        rendered = _normalize_channels_first(plugin.process(channels_first, float(sample_rate), reset=True))
        if rendered.shape[0] == 0 or rendered.shape[1] == 0:
            raise PluginHostError(f"external plugin {settings.name} returned empty audio instead of a valid channel/sample buffer")
        if not np.all(np.isfinite(rendered)):
            raise PluginHostError(f"external plugin {settings.name} returned non-finite audio; export aborted rather than writing invalid PCM")
        if preserve_tail:
            try:
                requested_limit = float(env_get("BDF_STUDIO_PLUGIN_TAIL_SECONDS", PLUGIN_TAIL_MAX_SECONDS))
            except Exception:
                requested_limit = PLUGIN_TAIL_MAX_SECONDS
            if not math.isfinite(requested_limit):
                requested_limit = PLUGIN_TAIL_MAX_SECONDS
            tail_limit = max(1, int(round(max(0.5, min(30.0, requested_limit)) * sample_rate)))
            tail_chunk = max(1, int(round(PLUGIN_TAIL_CHUNK_SECONDS * sample_rate)))
            flushed_parts = []
            fed_silence = 0
            saw_audible_tail = False
            consecutive_silent = 0
            while fed_silence < tail_limit:
                chunk_samples = min(tail_chunk, tail_limit - fed_silence)
                flush_input = np.zeros((input_channels, chunk_samples), dtype=np.float32)
                part = _normalize_channels_first(plugin.process(flush_input, float(sample_rate), reset=False))
                if part.shape[0] == 0 or part.shape[1] == 0:
                    raise PluginHostError(f"external plugin {settings.name} returned empty audio while flushing its tail")
                if not np.all(np.isfinite(part)):
                    raise PluginHostError(f"external plugin {settings.name} returned non-finite audio while flushing its tail")
                flushed_parts.append(part)
                fed_silence += chunk_samples
                peak = float(np.max(np.abs(part))) if part.size else 0.0
                if peak > 1e-6:
                    saw_audible_tail = True
                    consecutive_silent = 0
                elif saw_audible_tail:
                    consecutive_silent += 1
                    if consecutive_silent >= 2:
                        break
            if any(part.shape[1] for part in flushed_parts):
                channels = max([rendered.shape[0], *[part.shape[0] for part in flushed_parts]])
                def match_channels(array: np.ndarray) -> np.ndarray:
                    if array.shape[0] == channels:
                        return array
                    fixed = np.zeros((channels, array.shape[1]), dtype=np.float32)
                    fixed[:min(channels, array.shape[0])] = array[:min(channels, array.shape[0])]
                    return fixed
                rendered = match_channels(rendered)
                flushed = np.concatenate([match_channels(part) for part in flushed_parts], axis=1)
                rendered = np.concatenate([rendered, flushed], axis=1)
    except PluginHostError:
        raise
    except Exception as exc:
        raise PluginHostError(f"external plugin {settings.name} failed while processing audio: {type(exc).__name__}: {exc}") from exc

    target_channels = max(input_channels, 2) if (input_channels == 1 and rendered.shape[0] >= 2) else input_channels
    if rendered.shape[0] == 1 and target_channels >= 2:
        rendered = np.repeat(rendered, target_channels, axis=0)
    elif rendered.shape[0] < target_channels:
        padded = np.zeros((target_channels, rendered.shape[1]), dtype=np.float32)
        padded[:rendered.shape[0]] = rendered
        rendered = padded
    elif rendered.shape[0] > target_channels:
        rendered = rendered[:target_channels]
    output = np.ascontiguousarray(rendered.T, dtype=np.float32)
    input_length = len(data)
    if len(output) < input_length:
        padding = np.zeros((input_length - len(output), output.shape[1]), dtype=np.float32)
        output = np.concatenate([output, padding], axis=0)
    if preserve_tail:
        if len(output) > input_length:
            trailing = np.max(np.abs(output[input_length:]), axis=1)
            audible = np.flatnonzero(trailing > 1e-6)
            keep = input_length + (int(audible[-1]) + 1 if len(audible) else 0)
            output = output[:keep]
    else:
        output = output[:input_length]
    return np.asarray(output, dtype=np.float32)


def _process_external_plugin_isolated(
    effect,
    data: np.ndarray,
    sample_rate: int,
    *,
    preserve_tail: bool = False,
    timeout: float | None = None,
) -> np.ndarray:
    """Execute offline native VST3/AU rendering in an isolated subprocess with a hard timeout (ENG-D-01)."""
    import soundfile as sf

    settings = effect.external_plugin
    if settings is None:
        raise PluginHostError("external plugin effect is missing its settings snapshot")
    if data.ndim == 1:
        data = data[:, None]
    if not len(data):
        return data.astype(np.float32, copy=False)
    if timeout is None:
        raw_env_timeout = env_get("BDF_STUDIO_PLUGIN_RENDER_TIMEOUT_SECONDS", "")
        if raw_env_timeout:
            try:
                timeout_val = _validate_positive_timeout(float(raw_env_timeout), "render timeout")
            except Exception:
                timeout_val = max(30.0, len(data) / max(1.0, float(sample_rate)) * 4.0 + 30.0)
        else:
            timeout_val = max(30.0, len(data) / max(1.0, float(sample_rate)) * 4.0 + 30.0)
    else:
        timeout_val = _validate_positive_timeout(timeout, "render timeout")

    with tempfile.TemporaryDirectory(prefix="bdf-studio-plugin-render-") as temporary:
        tmp = Path(temporary)
        req_path = tmp / "request.json"
        in_wav = tmp / "input.wav"
        out_wav = tmp / "output.wav"
        res_path = tmp / "result.json"
        sf.write(str(in_wav), np.asarray(data, dtype=np.float32), int(sample_rate), subtype="FLOAT")
        req_payload = {
            "external_plugin": settings.model_dump(mode="json"),
            "sample_rate": int(sample_rate),
            "preserve_tail": bool(preserve_tail),
        }
        atomic_write_text(req_path, json.dumps(req_payload, ensure_ascii=False))
        command = [
            sys.executable,
            "-m",
            "bdf_studio.engines.plugins",
            "--render-plugin-worker",
            str(req_path),
            str(in_wav),
            str(out_wav),
            str(res_path),
        ]
        try:
            completed = _run_inspection_worker(command, timeout_val)
        except subprocess.TimeoutExpired as exc:
            raise PluginHostError(
                f"external plugin {settings.name} timed out after {timeout_val:.1f}s during offline render"
            ) from exc
        if res_path.exists():
            try:
                result_meta = json.loads(res_path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise PluginHostError(f"external plugin {settings.name} worker returned unreadable metadata") from exc
            if not result_meta.get("ok"):
                err_detail = _strip_plugin_host_error_prefix(
                    str(result_meta.get("error") or f"external plugin {settings.name} failed during render")
                )
                raise PluginHostError(err_detail or f"external plugin {settings.name} failed during render")
            if not out_wav.exists():
                raise PluginHostError(f"external plugin {settings.name} worker exited without writing rendered audio")
            rendered, _out_sr = sf.read(str(out_wav), dtype="float32", always_2d=True)
            return np.asarray(rendered, dtype=np.float32)
        stderr_tail = (completed.stderr or "").strip()[-400:]
        raise PluginHostError(
            f"external plugin {settings.name} crashed during isolated offline render (exit code {completed.returncode})"
            + (f": {stderr_tail}" if stderr_tail else "")
        )


def _render_worker() -> int:
    if len(sys.argv) != 6 or sys.argv[1] != "--render-plugin-worker":
        return 2
    import soundfile as sf

    req_path = Path(sys.argv[2])
    in_wav = Path(sys.argv[3])
    out_wav = Path(sys.argv[4])
    res_path = Path(sys.argv[5])
    try:
        req = json.loads(req_path.read_text(encoding="utf-8"))
        settings = ExternalPluginSettings.model_validate(req["external_plugin"])
        sample_rate = int(req["sample_rate"])
        preserve_tail = bool(req.get("preserve_tail", False))
        data, _in_sr = sf.read(str(in_wav), dtype="float32", always_2d=True)
        effect_stub = SimpleNamespace(external_plugin=settings)
        rendered = _process_external_plugin_in_process(
            effect_stub,
            np.asarray(data, dtype=np.float32),
            sample_rate,
            preserve_tail=preserve_tail,
        )
        sf.write(str(out_wav), np.asarray(rendered, dtype=np.float32), sample_rate, subtype="FLOAT")
        atomic_write_text(res_path, json.dumps({"ok": True}, ensure_ascii=False))
        return 0
    except Exception as exc:
        atomic_write_text(res_path, json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1


def process_external_plugin_effect(effect, data: np.ndarray, sample_rate: int, *, preserve_tail: bool = False) -> np.ndarray:
    """Render one active external insert; isolates real native VST3/AU plugins in a subprocess."""
    if _is_remote_plugin_execution_blocked():
        raise PluginHostError(
            "native plug-in execution is disabled in remote mode; set BDF_STUDIO_ALLOW_REMOTE_PLUGINS=1 on the host to allow"
        )
    settings = effect.external_plugin
    if settings is None:
        raise PluginHostError("external plugin effect is missing its settings snapshot")
    if settings.kind != "effect":
        raise PluginHostError(f"external plugin {settings.name} is not an audio effect; instrument inserts are not supported in M5.1")
    host = _require_host_module()
    plugin_path, plugin_format = _validated_existing_plugin_path(settings.path)
    if plugin_format != settings.format:
        raise PluginHostError(f"external plugin path no longer matches its saved {settings.format} format: {plugin_path}")

    force_in_process = str(env_get("BDF_STUDIO_PLUGIN_IN_PROCESS", "0") or "0").strip().lower() in {"1", "true", "yes"}
    is_real_native_host = getattr(host, "__name__", "") == "pedalboard" and not fixture_enabled()
    if is_real_native_host and not force_in_process:
        return _process_external_plugin_isolated(effect, data, sample_rate, preserve_tail=preserve_tail)
    return _process_external_plugin_in_process(effect, data, sample_rate, preserve_tail=preserve_tail)


def _worker_cli_main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--render-plugin-worker":
        return _render_worker()
    return _inspect_worker()


if __name__ == "__main__":
    raise SystemExit(_worker_cli_main())
