"""Optional Apache-2.0 MIDI-DDSP neural instrument renderer.

The engine is intentionally optional because TensorFlow/MIDI-DDSP is heavyweight and
uses legacy dependency pins. BDF Studio never substitutes a fake instrument when it is
missing; rendering fails with explicit setup guidance instead.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from bdf_studio.core.audio import read_audio, write_wav
from bdf_studio.core.instruments import (
    AI_INSTRUMENTS,
    ai_instrument_expression_override_parts,
    ai_instrument_note_lanes,
    ai_instrument_performance_segments,
    validate_instrument_name,
)
from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.platform_utils import env_get, is_windows, utf8_subprocess_env
from bdf_studio.engines.base import EngineUnavailable
from bdf_studio.engines.processes import CancellationToken, run_cancellable
from bdf_studio.exporters.midi_lrc import export_midi


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _executable_command(executable: str | Path) -> list[str]:
    """Build a CreateProcess/POSIX-safe command for script-style executables."""
    path = Path(str(executable))
    suffix = path.suffix.lower()
    if suffix == ".py":
        return [sys.executable, str(path)]
    if is_windows() and suffix in {".bat", ".cmd"}:
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", str(path)]
    return [str(executable)]


class MidiDDSPEngine:
    name = "MIDI-DDSP URMP (Apache-2.0 open neural instrument approximation)"

    def __init__(self, executable: str | None = None):
        self.executable = executable or env_get("BDF_STUDIO_MIDI_DDSP_EXECUTABLE") or self._default_executable()

    def _default_executable(self) -> str | None:
        candidates = (
            (_repo_root() / "engines/midi-ddsp-venv/Scripts/midi_ddsp_synthesize.exe", _repo_root() / "engines/midi-ddsp-venv/bin/midi_ddsp_synthesize")
            if is_windows()
            else (_repo_root() / "engines/midi-ddsp-venv/bin/midi_ddsp_synthesize",)
        )
        for local in candidates:
            if local.exists():
                return str(local)
        return shutil.which("midi_ddsp_synthesize")

    def availability_error(self) -> str | None:
        if not self.executable:
            return "MIDI-DDSP is not installed; run scripts/setup_midi_ddsp.sh or set BDF_STUDIO_MIDI_DDSP_EXECUTABLE"
        if not Path(self.executable).exists() and shutil.which(self.executable) is None:
            return f"MIDI-DDSP executable is unavailable: {self.executable}"
        return None

    def render_track(self, project: Project, track: Track, output_path: Path, cancellation: CancellationToken | None = None, progress=None) -> Path:
        error = self.availability_error()
        if error:
            raise EngineUnavailable(error)
        if track.type != TrackType.AI_INSTRUMENT:
            raise ValueError("MIDI-DDSP rendering requires an AI instrument track")
        instrument = validate_instrument_name(track.instrument_name)
        lanes = ai_instrument_note_lanes(project, track)
        note_count = sum(len(lane) for lane in lanes)
        if not note_count:
            raise ValueError("AI instrument track has no visible MIDI notes to render")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if progress:
            progress(0.12, "writing instrument MIDI performance")
        with tempfile.TemporaryDirectory(prefix="bdf-studio-midi-ddsp-", dir=output_path.parent) as temporary:
            work = Path(temporary)
            midi_path = work / "instrument.mid"
            overrides_path = work / "expression_overrides.json"
            expression_parts = ai_instrument_expression_override_parts(project, track, continuous_pitch_effects=True)
            overrides_path.write_text(json.dumps({"version": 1, "parts": expression_parts}, indent=2), encoding="utf-8")
            performance = ai_instrument_performance_segments(project, track, continuous_pitch_effects=True)
            solo_project = project.model_copy(deep=True)
            lane_tracks = []
            for lane_index, lane in enumerate(lanes):
                lane_track = track.model_copy(deep=True)
                lane_track.type = TrackType.MIDI
                lane_track.name = f"{track.name} — voice lane {lane_index + 1}"
                lane_track.midi_channel = None
                lane_track.midi_program = int(AI_INSTRUMENTS[instrument]["program"])
                lane_clips = []
                for clip in lane_track.midi_clips:
                    performed_notes = []
                    for event in lane:
                        if event["clip_id"] != clip.id:
                            continue
                        performed_notes.extend(performance.get((clip.id, event["note_index"]), []))
                    clip.notes = sorted(performed_notes, key=lambda note: (note.start_ticks, note.pitch, note.id))
                    if clip.notes:
                        lane_clips.append(clip)
                lane_track.midi_clips = lane_clips
                if lane_track.midi_clips:
                    lane_tracks.append(lane_track)
            solo_project.tracks = lane_tracks
            export_midi(solo_project, midi_path)
            render_dir = work / "rendered"
            driver_path = Path(__file__).with_name("midi_ddsp_render.py")
            executable_path = Path(str(self.executable))
            sibling_python_candidates = (
                executable_path.with_name("python.exe"),
                executable_path.with_name("python.bat"),
                executable_path.with_name("python.cmd"),
                executable_path.with_name("python.py"),
                executable_path.with_name("python"),
            )
            sibling_python = next((candidate for candidate in sibling_python_candidates if candidate.exists()), sibling_python_candidates[-1])
            use_expression_driver = (
                executable_path.stem.lower() == "midi_ddsp_synthesize"
                and sibling_python.exists()
                and driver_path.exists()
            )
            has_controller_curves = any(
                bool(points)
                for clip in track.midi_clips
                if not clip.disabled
                for key, points in (clip.controller_curves or {}).items()
                if key == "pitch_bend" or key.startswith("cc")
            )
            requires_expression_driver = has_controller_curves or any(
                any(key in note for key in ("vibrato", "brightness", "volume", "attack")) or "continuous_pitch" in note
                for part in expression_parts
                for note in part.get("notes", [])
            )
            if use_expression_driver:
                command = [
                    *_executable_command(sibling_python),
                    str(driver_path),
                    "--midi_path", str(midi_path),
                    "--output_dir", str(render_dir),
                    "--expression_overrides", str(overrides_path),
                ]
            elif requires_expression_driver:
                raise EngineUnavailable(
                    "AI-instrument expression/continuous pitch input requires BDF Studio's custom MIDI-DDSP driver; "
                    "install with scripts/setup_midi_ddsp.sh or use a midi_ddsp_synthesize launcher "
                    "with the MIDI-DDSP environment python beside it. The upstream stock CLI ignores "
                    "pitchbend/CC/expression data, so BDF Studio will not silently render this control away."
                )
            else:
                command = [
                    *_executable_command(self.executable),
                    "--midi_path", str(midi_path),
                    "--output_dir", str(render_dir),
                ]
            env = utf8_subprocess_env()
            env.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
            if progress:
                lane_suffix = f" across {len(lane_tracks)} monophonic voice lanes" if len(lane_tracks) > 1 else ""
                progress(0.22, f"running MIDI-DDSP {instrument} synthesis{lane_suffix}")
            result = run_cancellable(command, cancellation, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env, cwd=work)
            if result.returncode != 0:
                details = (result.stderr or result.stdout or "")[-1200:]
                raise EngineUnavailable(f"MIDI-DDSP synthesis failed ({result.returncode}): {details}")
            mix = render_dir / "instrument" / "mix.wav"
            if not mix.exists():
                candidates = list(render_dir.glob("**/mix.wav"))
                mix = candidates[0] if candidates else mix
            if not mix.exists():
                raise EngineUnavailable("MIDI-DDSP completed without producing mix.wav")
            audio, sample_rate = read_audio(mix)
            if not len(audio) or not np.isfinite(audio).all():
                raise EngineUnavailable("MIDI-DDSP produced non-finite or empty instrument audio")
            if float(np.max(np.abs(audio))) < 1e-8:
                raise EngineUnavailable("MIDI-DDSP produced silent/empty instrument audio")
            write_wav(output_path, audio, sample_rate, normalize=False)
        if progress:
            progress(0.9, "instrument audio rendered")
        return output_path
