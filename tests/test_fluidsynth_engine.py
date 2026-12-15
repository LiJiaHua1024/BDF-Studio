"""Quantitative integration tests for the optional FluidSynth GM backend."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from bdf_studio.core.midi_clips import (
    create_midi_clip,
    create_midi_track,
    replace_midi_clip_controller_curve,
    replace_midi_clip_notes,
)
from bdf_studio.core.models import EffectInstance, Project, ReverbSettings
from bdf_studio.engines.fluidsynth import FluidSynthUnavailable, fluidsynth_status, render_midi_clip
from bdf_studio.exporters.master import _midi_track_buffer


def _project_with_note(controller=None, pitch=60, velocity=100, duration=480, program=0):
    project = Project(title="FluidSynth test", ppq=480, bpm=120)
    track = create_midi_track(project, "Keys")
    track.midi_program = program
    clip = create_midi_clip(project, track.id, 0, duration)
    replace_midi_clip_notes(project, clip.id, [{"start_ticks": 0, "duration_ticks": duration, "pitch": pitch, "velocity": velocity}])
    if controller:
        replace_midi_clip_controller_curve(project, clip.id, controller[0], controller[1])
    return project, track, clip


def _render(controller=None, pitch=60, velocity=100, duration=480, program=0, sample_rate=8000):
    project, track, clip = _project_with_note(controller, pitch, velocity, duration, program)
    return render_midi_clip(project, track, clip, sample_rate, tail_seconds=0.35)


def _rms(data):
    return float(np.sqrt(np.mean(np.square(data)))) if len(data) else 0.0


requires_fluidsynth = pytest.mark.skipif(not fluidsynth_status()["available"], reason="FluidSynth/shared GM SF2 not installed")


@requires_fluidsynth
def test_fluidsynth_renders_stereo_gm_audio_with_reverb_tail():
    status = fluidsynth_status()
    assert status["version"]
    audio = _render()
    assert audio.shape[1] == 2
    assert np.isfinite(audio).all()
    assert float(np.max(np.abs(audio))) > 0.005
    clip_samples = int(0.5 * 8000)
    assert len(audio) > clip_samples + int(0.3 * 8000)
    early_tail = _rms(audio[clip_samples:clip_samples + 800])
    late_tail = _rms(audio[-800:])
    assert early_tail > late_tail > 1e-6


@requires_fluidsynth
def test_fluidsynth_renders_at_required_48khz_sample_rate():
    audio = _render(duration=240, sample_rate=48000)
    expected = int(np.ceil((0.25 + 0.35) * 48000)) + 1
    assert abs(len(audio) - expected) <= 2
    assert audio.shape[1] == 2
    assert float(np.max(np.abs(audio))) > 0.005


@requires_fluidsynth
def test_fluidsynth_program_velocity_pitch_bend_and_cc_semantics():
    piano = _render(program=0)
    violin = _render(program=40)
    assert piano.shape == violin.shape
    assert float(np.mean(np.abs(piano - violin))) > 1e-4

    soft = _render(velocity=30)
    loud = _render(velocity=127)
    assert _rms(loud[:4000]) > _rms(soft[:4000]) * 1.5

    bent = _render(controller=("pitch_bend", [{"tick": 0, "value": 0}, {"tick": 240, "value": 8191}]))
    plain = _render()
    assert float(np.mean(np.abs(bent - plain))) > 1e-4

    volume_off = _render(controller=("cc7", [{"tick": 0, "value": 0}]))
    expression_off = _render(controller=("cc11", [{"tick": 0, "value": 0}]))
    modulation = _render(controller=("cc1", [{"tick": 0, "value": 0}, {"tick": 240, "value": 127}]))
    assert _rms(volume_off) < _rms(plain) * 0.2
    assert _rms(expression_off) < _rms(plain) * 0.2
    assert float(np.mean(np.abs(modulation - plain))) > 1e-5

    left = _render(controller=("cc10", [{"tick": 0, "value": 0}]))
    right = _render(controller=("cc10", [{"tick": 0, "value": 127}]))
    assert _rms(left[:500, 0]) > _rms(left[:500, 1]) * 1.3
    assert _rms(right[:500, 1]) > _rms(right[:500, 0]) * 1.3


@requires_fluidsynth
def test_fluidsynth_follows_project_tempo_map_event_times():
    from bdf_studio.core.models import TempoPoint

    project, track, clip = _project_with_note(duration=480)
    constant = render_midi_clip(project, track, clip, 8000, tail_seconds=0.1)
    project.tempo_map = [TempoPoint(ticks=0, bpm=120.0), TempoPoint(ticks=240, bpm=60.0)]
    slowed = render_midi_clip(project, track, clip, 8000, tail_seconds=0.1)
    expected_extra = int(round(0.25 * 8000))
    assert abs((len(slowed) - len(constant)) - expected_extra) <= 3
    assert _rms(slowed[:100]) > 1e-5


@requires_fluidsynth
def test_master_midi_export_uses_fluidsynth_when_available():
    project, track, _clip = _project_with_note()
    rendered = _midi_track_buffer(project, track, 8000, apply_track_mixdown=False)
    assert rendered is not None
    audio, sample_rate = rendered
    assert sample_rate == 8000
    assert audio.shape[1] == 2
    assert float(np.max(np.abs(audio))) > 0.005


@requires_fluidsynth
def test_fluidsynth_render_feeds_insert_effects_and_reverb_export_tail():
    project, track, _clip = _project_with_note(duration=480)
    dry, sample_rate = _midi_track_buffer(project, track, 48000, apply_track_mixdown=False)
    track.effects.append(EffectInstance(type="little_reverb", little_reverb=ReverbSettings(preset="hall", wet_percent=80.0)))
    wet, wet_sample_rate = _midi_track_buffer(project, track, 48000, apply_track_mixdown=False)
    assert sample_rate == wet_sample_rate == 48000
    # FluidSynth's own 1.8s release is nearly silent before the convolution tail starts;
    # after equal-power reverb normalization only the first part of that tail remains above
    # the export noise floor, so the extension is shorter than the raw hall IR length.
    assert len(wet) > len(dry) + int(0.1 * sample_rate)
    overlap = min(len(dry), len(wet))
    assert float(np.mean(np.abs(wet[:overlap] - dry[:overlap]))) > 1e-5
    late_tail = wet[len(dry):]
    assert _rms(late_tail) > 1e-6


def test_missing_fluidsynth_falls_back_to_documented_preview(monkeypatch):
    def _missing_cdll(_name):
        raise OSError("missing FluidSynth library")

    monkeypatch.setattr("ctypes.util.find_library", lambda _name: None)
    monkeypatch.setattr("ctypes.CDLL", _missing_cdll)
    project, track, clip = _project_with_note()
    with pytest.raises(FluidSynthUnavailable):
        render_midi_clip(project, track, clip, 8000, tail_seconds=0.1)
    rendered = _midi_track_buffer(project, track, 8000, apply_track_mixdown=False)
    assert rendered is not None
    assert float(np.max(np.abs(rendered[0]))) > 0.005


def test_windows_fluidsynth_library_falls_back_to_libfluidsynth3_dll(monkeypatch):
    from bdf_studio.engines import fluidsynth as fs_mod

    sentinel = object()
    tried: list[str] = []

    def _fake_cdll(name):
        tried.append(name)
        if name == "libfluidsynth-3.dll":
            return sentinel
        raise OSError(f"not found: {name}")

    monkeypatch.setattr(fs_mod, "is_windows", lambda: True)
    monkeypatch.setattr(fs_mod.ctypes.util, "find_library", lambda _name: None)
    monkeypatch.setattr(fs_mod.ctypes, "CDLL", _fake_cdll)
    assert fs_mod._library() is sentinel
    assert tried == ["libfluidsynth-3.dll"]


def test_windows_fluidsynth_candidates_include_chocolatey_dll_layout(monkeypatch):
    from bdf_studio.engines import fluidsynth as fs_mod

    monkeypatch.setattr(fs_mod, "is_windows", lambda: True)
    monkeypatch.delenv("BDF_STUDIO_FLUIDSYNTH_DLL", raising=False)
    monkeypatch.delenv("BDF_STUDIO_FLUIDSYNTH_DLL", raising=False)
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    monkeypatch.setenv("ProgramFiles(x86)", r"C:\Program Files (x86)")
    candidates = [item.replace("\\", "/") for item in fs_mod._windows_library_candidates()]
    assert "C:/tools/fluidsynth/bin/libfluidsynth-3.dll" in candidates
    assert "C:/Program Files/fluidsynth/bin/libfluidsynth-3.dll" in candidates


def test_windows_soundfont_candidates_include_appdata_and_default_paths(monkeypatch, tmp_path):
    from bdf_studio.engines import fluidsynth as fs_mod

    custom = tmp_path / "custom.sf2"
    local_app = tmp_path / "local_app"
    prog_data = tmp_path / "prog_data"
    monkeypatch.setattr(fs_mod, "is_windows", lambda: True)
    monkeypatch.setenv("BDF_STUDIO_FLUIDSYNTH_SF2", str(custom))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("PROGRAMDATA", str(prog_data))
    candidates = fs_mod._soundfont_candidates()
    assert candidates[0] == custom
    bdf_gs = local_app / "BDFStudio" / "soundfonts" / "GeneralUser_GS.sf2"
    openace_r3 = local_app / "OpenACE" / "soundfonts" / "FluidR3_GM.sf2"
    prog_r3 = prog_data / "OpenACE" / "soundfonts" / "FluidR3_GM.sf2"
    c_fallback = Path("C:/soundfonts/FluidR3_GM.sf2")
    assert bdf_gs in candidates
    assert openace_r3 in candidates
    assert prog_r3 in candidates
    assert c_fallback in candidates
    assert candidates.index(bdf_gs) < candidates.index(c_fallback)
    assert candidates.index(openace_r3) < candidates.index(c_fallback)
    assert candidates.index(prog_r3) < candidates.index(c_fallback)
