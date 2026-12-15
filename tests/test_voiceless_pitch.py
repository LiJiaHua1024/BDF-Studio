import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import EnvelopePoint, Note, Project, Track
from bdf_studio.core.pitch import pitch_curve_for_notes, pitch_envelope_state
from bdf_studio.engines.fixture import FixtureVocalEngine
from bdf_studio.engines.soulx import _f0_for_notes


def _project_with_voiceless_automation():
    project = Project(title="voiceless pitch", bpm=120)
    track = Track(name="lead")
    track.add_note(Note(start_ticks=0, duration_ticks=960, pitch=60, lyric="la"))
    track.automation.pitch_cents = [
        EnvelopePoint(ticks=240, value=0.0, voiced=False),
        EnvelopePoint(ticks=480, value=0.0, voiced=True),
    ]
    project.add_track(track)
    return project, track


def test_pitch_envelope_state_is_forward_held_and_legacy_points_reset_to_voiced():
    points = [
        EnvelopePoint(ticks=240, value=0.0, voiced=False),
        EnvelopePoint(ticks=480, value=0.0),
    ]
    assert pitch_envelope_state(points, 239) == (0.0, True)
    assert pitch_envelope_state(points, 240) == (0.0, False)
    assert pitch_envelope_state(points, 479) == (0.0, False)
    assert pitch_envelope_state(points, 480) == (0.0, True)


def test_soulx_target_f0_uses_zero_only_inside_explicit_voiceless_segments():
    project, track = _project_with_voiceless_automation()
    f0 = _f0_for_notes(project, track.sorted_notes(), 1000, track.automation.pitch_cents)

    def at(seconds):
        return f0[int(round(seconds * 1000 / 20.0))]

    assert at(0.24) > 0
    assert at(0.26) == 0
    assert at(0.48) == 0
    assert at(0.52) > 0


def test_diagnostic_target_f0_keeps_voiceless_segments_nan_not_zero_hz():
    project, track = _project_with_voiceless_automation()
    times, f0 = pitch_curve_for_notes(project, track.sorted_notes(), pitch_automation=track.automation.pitch_cents)

    def at(seconds):
        return f0[int(round(seconds * 100))]

    assert np.isfinite(at(0.24))
    assert not np.isfinite(at(0.26))
    assert not np.isfinite(at(0.48))
    assert np.isfinite(at(0.52))


def test_fixture_voiceless_segments_remove_harmonic_output(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    project, track = _project_with_voiceless_automation()
    output = tmp_path / "voiceless.wav"
    FixtureVocalEngine().render_score(project, track, output)
    audio, sr = sf.read(str(output))

    def rms(start, end):
        segment = np.asarray(audio[int(start * sr):int(end * sr)], dtype=np.float32)
        return float(np.sqrt(np.mean(segment ** 2)))

    assert rms(0.08, 0.20) > 0.01
    assert rms(0.28, 0.45) == pytest.approx(0.0, abs=1e-8)
    assert rms(0.55, 0.80) > 0.01


def test_absolute_pitch_automation_interpolates_relative_to_written_note():
    points = [
        EnvelopePoint(ticks=0, value=0, absolute_pitch=62),
        EnvelopePoint(ticks=480, value=0, absolute_pitch=64),
    ]
    assert pitch_envelope_state(points, 0, 60)[0] == pytest.approx(200)
    assert pitch_envelope_state(points, 240, 60)[0] == pytest.approx(300)
    assert pitch_envelope_state(points, 480, 60)[0] == pytest.approx(400)


def test_mixed_absolute_and_legacy_pitch_automation_interpolates_in_midi_space():
    points = [
        EnvelopePoint(ticks=0, value=0, absolute_pitch=62),
        EnvelopePoint(ticks=480, value=100),
    ]
    assert pitch_envelope_state(points, 240, 60)[0] == pytest.approx(150)


def test_legacy_pitch_automation_without_absolute_points_is_unchanged():
    points = [EnvelopePoint(ticks=0, value=0), EnvelopePoint(ticks=480, value=100)]
    assert pitch_envelope_state(points, 240, 60)[0] == pytest.approx(50)


def test_invalid_absolute_pitch_project_validation_rejects_loudly():
    from bdf_studio.core.editing import validate_project

    project = Project(bpm=120)
    track = project.add_track(Track(name="Lead"))
    track.automation.pitch_cents.append(EnvelopePoint(ticks=0, value=0, absolute_pitch=128))
    with pytest.raises(ValueError, match="absolute_pitch"):
        validate_project(project)
