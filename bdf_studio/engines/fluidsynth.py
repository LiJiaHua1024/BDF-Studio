"""Optional offline FluidSynth General MIDI renderer.

The renderer uses the system FluidSynth shared library through ctypes so the Python
package remains optional and portable. When the library or a General MIDI SF2 is
unavailable, callers can fall back to BDF Studio's documented deterministic preview
synthesis instead of failing CPU-only authoring or CI.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import math
import os
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np

from bdf_studio.core.expression import _seconds_to_ticks_array
from bdf_studio.core.midi_clips import control_value_at
from bdf_studio.core.platform_utils import env_get, is_windows

_CONTROL_STEP_SECONDS = 0.01
_DEFAULT_TAIL_SECONDS = 2.0
_AI_ONLY_KEYS = {"vibrato", "brightness", "volume", "attack"}


class FluidSynthUnavailable(RuntimeError):
    """Raised when FluidSynth or a usable GM SoundFont is not installed."""


def _windows_library_candidates() -> list[str]:
    candidates: list[str] = []
    configured = env_get("BDF_STUDIO_FLUIDSYNTH_DLL", "").strip()
    if configured:
        candidates.append(str(Path(configured).expanduser()))
    for name in ("libfluidsynth-3", "libfluidsynth-2", "libfluidsynth", "fluidsynth"):
        resolved = ctypes.util.find_library(name)
        if resolved:
            candidates.append(resolved)
    candidates.extend(("libfluidsynth-3.dll", "libfluidsynth-2.dll", "libfluidsynth.dll", "fluidsynth.dll"))

    # Chocolatey extracts FluidSynth to C:\tools\fluidsynth and exposes only a
    # shim executable through PATH, which does not make the DLL discoverable by
    # ctypes. Probe the package layout directly as well as common installer dirs.
    program_files = [
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
    ]
    install_dirs = [Path("C:/tools/fluidsynth/bin")]
    install_dirs.extend(Path(base) / "fluidsynth" / "bin" for base in program_files if base)
    install_dirs.extend(Path(base) / "FluidSynth" / "bin" for base in program_files if base)
    for directory in install_dirs:
        candidates.extend(
            str(directory / name)
            for name in ("libfluidsynth-3.dll", "libfluidsynth-2.dll", "libfluidsynth.dll", "fluidsynth.dll")
        )
    return list(dict.fromkeys(candidates))


def _library() -> ctypes.CDLL | None:
    if is_windows():
        for candidate in _windows_library_candidates():
            try:
                return ctypes.CDLL(candidate)
            except OSError:
                continue
        return None
    path = ctypes.util.find_library("fluidsynth")
    if not path:
        return None
    try:
        return ctypes.CDLL(path)
    except OSError:
        return None


def _soundfont_candidates() -> list[Path]:
    candidates: list[Path] = []
    configured = env_get("BDF_STUDIO_FLUIDSYNTH_SF2", "").strip()
    if configured:
        candidates.append(Path(configured).expanduser())
    data_dir = env_get("BDF_STUDIO_DATA_DIR", "").strip()
    search_roots: list[Path] = []
    if data_dir:
        search_roots.append(Path(data_dir).expanduser() / "soundfonts")
    else:
        search_roots.append(Path(__file__).resolve().parents[2] / "data" / "soundfonts")
    if is_windows():
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        program_data = os.environ.get("PROGRAMDATA", "").strip()
        if local_app_data:
            search_roots.append(Path(local_app_data) / "BDFStudio" / "soundfonts")
        if program_data:
            search_roots.append(Path(program_data) / "BDFStudio" / "soundfonts")
    for root in search_roots:
        for preferred in ("GeneralUser_GS.sf2", "FluidR3_GM.sf2"):
            candidates.append(root / preferred)
        try:
            if root.is_dir():
                for sf in sorted(root.glob("*.sf2")):
                    if sf not in candidates:
                        candidates.append(sf)
        except OSError:
            pass
    if is_windows():
        candidates.append(Path("C:/soundfonts/FluidR3_GM.sf2"))
    candidates.extend(
        Path(item)
        for item in (
            "/usr/share/sounds/sf2/default-GM.sf2",
            "/usr/share/sounds/sf2/FluidR3_GM.sf2",
            "/usr/share/soundfonts/FluidR3_GM.sf2",
            "/usr/local/share/sounds/sf2/default-GM.sf2",
        )
    )
    return candidates


def _is_valid_sf2(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        with path.open("rb") as handle:
            header = handle.read(12)
        return len(header) == 12 and header[:4] == b"RIFF" and header[8:12] == b"sfbk"
    except OSError:
        return False


def find_gm_soundfont() -> str | None:
    """Return the first existing freely redistributable GM SF2 path."""
    for path in _soundfont_candidates():
        if _is_valid_sf2(path):
            return str(path)
    return None


def fluidsynth_status() -> dict[str, Any]:
    """Inspect FluidSynth runtime availability without creating a synth."""
    lib = _library()
    soundfont = find_gm_soundfont()
    executable = shutil.which("fluidsynth")
    version = None
    if lib is not None:
        try:
            lib.fluid_version_str.restype = ctypes.c_char_p
            version = lib.fluid_version_str().decode("utf-8", errors="replace")
        except (AttributeError, UnicodeError):
            version = None
    available = lib is not None and soundfont is not None
    if available:
        detail = f"FluidSynth {version or 'runtime'} ready with GM SoundFont."
    elif lib is None:
        detail = "FluidSynth shared library is not installed; MIDI export uses the documented fallback synth."
    else:
        detail = (
            "FluidSynth shared library is installed, but no GM SF2 SoundFont was found. "
            "Install GeneralUser GS or FluidR3 GM in System Diagnostics (or set BDF_STUDIO_FLUIDSYNTH_SF2)."
        )
    return {
        "available": available,
        "library_installed": lib is not None,
        "executable": executable,
        "version": version,
        "soundfont_path": soundfont,
        "detail": detail,
    }


def _configure_api(lib: ctypes.CDLL) -> None:
    """Declare the small FluidSynth C API subset used by the offline renderer."""
    lib.new_fluid_settings.restype = ctypes.c_void_p
    lib.delete_fluid_settings.argtypes = [ctypes.c_void_p]
    lib.fluid_settings_setnum.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_double]
    lib.fluid_settings_setint.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.new_fluid_synth.argtypes = [ctypes.c_void_p]
    lib.new_fluid_synth.restype = ctypes.c_void_p
    lib.delete_fluid_synth.argtypes = [ctypes.c_void_p]
    lib.fluid_synth_sfload.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.fluid_synth_sfload.restype = ctypes.c_int
    lib.fluid_synth_program_change.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.fluid_synth_noteon.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.fluid_synth_noteoff.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.fluid_synth_cc.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.fluid_synth_pitch_bend.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.fluid_synth_write_float.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_int,
        ctypes.c_int,
    ]


class _Synth:
    """One short-lived offline FluidSynth instance."""

    def __init__(self, soundfont_path: str, sample_rate: int, polyphony: int = 256):
        self.lib = _library()
        if self.lib is None:
            raise FluidSynthUnavailable("FluidSynth shared library is not installed")
        _configure_api(self.lib)
        self.settings = self.lib.new_fluid_settings()
        self.synth = None
        if not self.settings:
            raise FluidSynthUnavailable("Unable to allocate FluidSynth settings")
        try:
            self.lib.fluid_settings_setnum(self.settings, b"synth.sample-rate", float(sample_rate))
            self.lib.fluid_settings_setint(self.settings, b"synth.polyphony", int(polyphony))
            self.lib.fluid_settings_setint(self.settings, b"synth.reverb.active", 1)
            self.lib.fluid_settings_setint(self.settings, b"synth.chorus.active", 1)
            self.synth = self.lib.new_fluid_synth(self.settings)
            if not self.synth:
                raise FluidSynthUnavailable("Unable to allocate FluidSynth synthesizer")
            loaded = self.lib.fluid_synth_sfload(self.synth, os.fsencode(soundfont_path), 1)
            if loaded < 0:
                raise FluidSynthUnavailable(f"Unable to load GM SoundFont: {soundfont_path}")
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        """Release FluidSynth objects in reverse ownership order."""
        if self.synth:
            self.lib.delete_fluid_synth(self.synth)
            self.synth = None
        if self.settings:
            self.lib.delete_fluid_settings(self.settings)
            self.settings = None

    def render(self, events: list[tuple[int, int, tuple[int, ...]]], total_samples: int, *, cancellation: Any = None) -> np.ndarray:
        """Render sample-scheduled events into a stereo float32 buffer."""
        if cancellation is not None and getattr(cancellation, "cancelled", False):
            from bdf_studio.engines.processes import JobCancelled

            raise JobCancelled("cancelled before FluidSynth render")
        if total_samples <= 0:
            return np.zeros((0, 2), dtype=np.float32)
        output = np.zeros((int(total_samples), 2), dtype=np.float32)
        grouped: dict[int, list[tuple[int, tuple[int, ...]]]] = {}
        for sample, kind, args in events:
            if 0 <= sample < total_samples:
                grouped.setdefault(sample, []).append((kind, args))

        def render_until(cursor: int, end: int) -> None:
            if end <= cursor:
                return
            if cancellation is not None and getattr(cancellation, "cancelled", False):
                from bdf_studio.engines.processes import JobCancelled

                raise JobCancelled("cancelled during FluidSynth render")
            count = end - cursor
            left = (ctypes.c_float * count)()
            right = (ctypes.c_float * count)()
            self.lib.fluid_synth_write_float(self.synth, count, left, 0, 1, right, 0, 1)
            output[cursor:end, 0] = np.frombuffer(left, dtype=np.float32)
            output[cursor:end, 1] = np.frombuffer(right, dtype=np.float32)

        cursor = 0
        for sample in sorted(grouped):
            if cancellation is not None and getattr(cancellation, "cancelled", False):
                from bdf_studio.engines.processes import JobCancelled

                raise JobCancelled("cancelled during FluidSynth render")
            render_until(cursor, sample)
            for kind, args in sorted(grouped[sample], key=lambda item: item[0]):
                if kind == 0:
                    self.lib.fluid_synth_program_change(self.synth, args[0], args[1])
                elif kind == 1:
                    self.lib.fluid_synth_cc(self.synth, args[0], args[1], args[2])
                elif kind == 2:
                    self.lib.fluid_synth_pitch_bend(self.synth, args[0], args[1])
                elif kind == 3:
                    self.lib.fluid_synth_noteoff(self.synth, args[0], args[1])
                elif kind == 4:
                    self.lib.fluid_synth_noteon(self.synth, args[0], args[1], args[2])
            cursor = sample
        render_until(cursor, total_samples)
        if output.size and not np.all(np.isfinite(output)):
            raise RuntimeError("FluidSynth produced non-finite audio samples")
        return output


def _controller_keys(curves: dict[str, Any]) -> Iterable[str]:
    return (
        key
        for key in (curves or {})
        if key == "pitch_bend"
        or (key.startswith("cc") and key[2:].isdigit() and 0 <= int(key[2:]) <= 127)
    )



def render_midi_clip(project, track, clip, sample_rate: int, tail_seconds: float = _DEFAULT_TAIL_SECONDS, *, cancellation: Any = None) -> np.ndarray:
    """Render one MIDI clip through FluidSynth at exact project tempo-map times.

    Controller anchors are sampled at 10 ms plus exact anchor times, preserving the
    editor's linear automation semantics rather than reducing them to sparse jumps.
    """
    if cancellation is not None and getattr(cancellation, "cancelled", False):
        from bdf_studio.engines.processes import JobCancelled

        raise JobCancelled("cancelled before MIDI clip render")
    status = fluidsynth_status()
    if not status["available"]:
        raise FluidSynthUnavailable(str(status["detail"]))
    clip_start_seconds = project.ticks_to_seconds(clip.start_ticks)
    clip_end_seconds = project.ticks_to_seconds(clip.end_ticks)
    clip_duration_seconds = max(0.0, clip_end_seconds - clip_start_seconds)
    if clip_duration_seconds <= 0:
        return np.zeros((0, 2), dtype=np.float32)
    channel = max(0, min(15, int(track.midi_channel if track.midi_channel is not None else 0)))
    events: list[tuple[int, int, tuple[int, ...]]] = []
    program = track.midi_program if track.midi_program is not None else 0
    events.append((0, 0, (channel, int(program))))

    switch_cc_keys = {"cc64", "cc66", "cc67", "cc68", "cc69"}
    release_pedal_keys = {"cc64", "cc66"}
    clip_end_sample = max(0, int(round(clip_duration_seconds * sample_rate)))

    for key in _controller_keys(clip.controller_curves):
        points = (clip.controller_curves or {}).get(key) or []
        if key in _AI_ONLY_KEYS or not points:
            continue
        if key in switch_cc_keys:
            ordered_pts = sorted(points, key=lambda p: int(p.tick))
            cc_num = int(key[2:])
            last_value: int | None = None
            # Initial state at tick 0 from any point at or before tick 0
            initial_pts = [p for p in ordered_pts if int(p.tick) <= 0]
            if initial_pts:
                initial_val = max(0, min(127, int(round(float(initial_pts[-1].value)))))
                events.append((0, 1, (channel, cc_num, initial_val)))
                last_value = initial_val
            for point in ordered_pts:
                pt_tick = int(point.tick)
                if pt_tick <= 0 or pt_tick > int(clip.duration_ticks):
                    continue
                absolute = project.ticks_to_seconds(clip.start_ticks + pt_tick)
                local_seconds = max(0.0, min(clip_duration_seconds, absolute - clip_start_seconds))
                sample = max(0, int(round(local_seconds * sample_rate)))
                integer = max(0, min(127, int(round(float(point.value)))))
                if integer != last_value:
                    events.append((sample, 1, (channel, cc_num, integer)))
                    last_value = integer
            if key in release_pedal_keys and last_value is not None and last_value >= 64:
                events.append((clip_end_sample, 1, (channel, cc_num, 0)))
            continue

        control_times = {0.0, clip_duration_seconds}
        steps = int(math.ceil(clip_duration_seconds / _CONTROL_STEP_SECONDS))
        control_times.update(index * _CONTROL_STEP_SECONDS for index in range(steps + 1))
        for point in points:
            if 0 <= point.tick <= clip.duration_ticks:
                absolute = project.ticks_to_seconds(clip.start_ticks + int(point.tick))
                control_times.add(max(0.0, absolute - clip_start_seconds))
        last_value = None
        ordered_times = sorted(time for time in control_times if 0 <= time <= clip_duration_seconds + 1e-9)
        absolute_seconds = clip_start_seconds + np.asarray(ordered_times, dtype=np.float64)
        absolute_ticks = _seconds_to_ticks_array(project, absolute_seconds)
        for local_seconds, absolute_tick in zip(ordered_times, absolute_ticks, strict=False):
            value = control_value_at(points, absolute_tick - clip.start_ticks, key)
            sample = max(0, int(round(local_seconds * sample_rate)))
            if key == "pitch_bend":
                integer = max(0, min(16383, int(round(value + 8192))))
                kind, args = 2, (channel, integer)
            else:
                integer = max(0, min(127, int(round(value))))
                kind, args = 1, (channel, int(key[2:]), integer)
            if integer != last_value:
                events.append((sample, kind, args))
                last_value = integer

    note_count = 0
    for note in clip.notes:
        local_start = max(0, int(note.start_ticks))
        local_end = min(int(clip.duration_ticks), int(note.start_ticks) + int(note.duration_ticks))
        if local_end <= local_start:
            continue
        start_seconds = project.ticks_to_seconds(clip.start_ticks + local_start) - clip_start_seconds
        end_seconds = project.ticks_to_seconds(clip.start_ticks + local_end) - clip_start_seconds
        if end_seconds <= start_seconds:
            continue
        pitch = max(0, min(127, int(note.pitch)))
        velocity = max(0, min(127, int(note.velocity)))
        start_sample = max(0, int(round(start_seconds * sample_rate)))
        end_sample = max(0, int(round(end_seconds * sample_rate)))
        if end_sample <= start_sample:
            end_sample = start_sample + 1
        events.append((start_sample, 4, (channel, pitch, velocity)))
        events.append((end_sample, 3, (channel, pitch)))
        note_count += 1
    if not note_count:
        return np.zeros((0, 2), dtype=np.float32)

    total_seconds = clip_duration_seconds + max(0.0, float(tail_seconds))
    max_event_sample = max((ev[0] for ev in events), default=0)
    total_samples = max(1, int(math.ceil(total_seconds * sample_rate)) + 1, max_event_sample + 1)
    synth = _Synth(str(status["soundfont_path"]), sample_rate)
    try:
        rendered = synth.render(sorted(events, key=lambda item: (item[0], item[1])), total_samples, cancellation=cancellation)
    finally:
        synth.close()
    fade_samples = min(len(rendered), max(1, int(round(sample_rate * 0.01))))
    if fade_samples > 1:
        ramp = np.linspace(1.0, 0.0, fade_samples, dtype=np.float32)[:, None]
        rendered[-fade_samples:] *= ramp
    return rendered
