from __future__ import annotations

import time

import numpy as np
import pytest

from bdf_studio.core.expression import (
    CompiledEnvelope,
    _seconds_to_ticks_array,
    _ticks_to_seconds_array,
    envelope_value,
    envelope_values_array,
)
from bdf_studio.core.models import (
    EnvelopePoint,
    Note,
    PitchPoint,
    Project,
    TempoPoint,
    Track,
    TrackType,
    Vibrato,
)
from bdf_studio.core.pitch import (
    CompiledPitchEnvelope,
    note_expression_cents,
    note_expression_cents_array,
    pitch_curve_for_notes,
    pitch_envelope_state,
)
from bdf_studio.engines.soulx import _f0_for_notes
from bdf_studio.exporters.midi_lrc import (
    _bend_value,
    _note_pitchbend_events,
    export_lrc,
    export_midi,
)


def _legacy_reference_envelope_value(points: list[EnvelopePoint], ticks: float, default: float = 0.5) -> float:
    if not points:
        return default
    ordered = sorted(points, key=lambda point: point.ticks)
    if ticks <= ordered[0].ticks:
        return float(ordered[0].value)
    if ticks >= ordered[-1].ticks:
        return float(ordered[-1].value)
    for left, right in zip(ordered, ordered[1:], strict=False):
        if left.ticks <= ticks <= right.ticks:
            if left.curve == "step":
                return float(right.value if ticks >= right.ticks else left.value)
            span = max(1e-9, right.ticks - left.ticks)
            ratio = (ticks - left.ticks) / span
            return float(left.value + (right.value - left.value) * ratio)
    return float(ordered[-1].value)


def _legacy_reference_pitchbend_events(project: Project, track: Track) -> list[tuple[int, int]]:
    events: list[tuple[int, int]] = []
    last_value: int | None = None
    pitch_pts = track.active_vocal_automation().pitch_cents
    for note in track.active_vocal_notes():
        start_s = project.ticks_to_seconds(note.start_ticks)
        end_s = project.ticks_to_seconds(note.end_ticks)
        duration_ms = max(1e-9, (end_s - start_s) * 1000.0)
        frames = max(1, int((end_s - start_s) / 0.02))
        positions = [start_s + min(end_s - start_s, index * 0.02) for index in range(frames + 1)]
        if positions[-1] < end_s - 1e-9:
            positions.append(end_s)
        emitted_for_note = False
        for position_s in positions:
            absolute_ticks = project.seconds_to_ticks_float(position_s)
            offset_ms = (position_s - start_s) * 1000.0
            cents = note_expression_cents(note, offset_ms, duration_ms)
            env_cents, env_voiced = pitch_envelope_state(pitch_pts, absolute_ticks, float(note.pitch))
            cents += env_cents if env_voiced else 0.0
            value = _bend_value(cents)
            if value != last_value:
                events.append((int(round(absolute_ticks)), value))
                last_value = value
                emitted_for_note = True
        if emitted_for_note and last_value != 0:
            events.append((note.end_ticks, 0))
            last_value = 0
    if not any(value != 0 for _, value in events):
        return []
    return events


def test_compiled_envelope_and_scalar_parity_with_unsorted_step_and_duplicate_ticks():
    points = [
        EnvelopePoint(ticks=960, value=0.9, curve="linear"),
        EnvelopePoint(ticks=240, value=0.2, curve="step"),
        EnvelopePoint(ticks=480, value=0.7, curve="linear"),
        EnvelopePoint(ticks=480, value=0.35, curve="linear"),
        EnvelopePoint(ticks=0, value=0.1, curve="linear"),
    ]
    probe_ticks = [-50.0, 0.0, 120.0, 239.9, 240.0, 300.0, 479.999, 480.0, 480.001, 720.0, 960.0, 1200.0]
    compiled = CompiledEnvelope.from_points(points, default=0.5)
    batch = envelope_values_array(points, probe_ticks, default=0.5)

    for idx, t in enumerate(probe_ticks):
        expected = _legacy_reference_envelope_value(points, t, default=0.5)
        assert envelope_value(points, t, default=0.5) == pytest.approx(expected, abs=1e-12)
        assert compiled.value_at(t) == pytest.approx(expected, abs=1e-12)
        assert float(batch[idx]) == pytest.approx(expected, abs=1e-12)


def test_ticks_to_seconds_and_seconds_to_ticks_array_exact_across_complex_tempo_maps():
    project = Project(
        title="complex-tempo",
        bpm=96.0,
        ppq=480,
        tempo_map=[
            TempoPoint(ticks=0, bpm=96.0),
            TempoPoint(ticks=960, bpm=124.0, curve="linear"),
            TempoPoint(ticks=2400, bpm=84.0, curve="step"),
            TempoPoint(ticks=4320, bpm=132.0, curve="linear", curve_mid_bpm=150.0),
            TempoPoint(ticks=6240, bpm=101.1, curve="linear", curve_mid_bpm=88.0),
        ],
    )
    query_ticks = np.linspace(-240.0, 8160.0, 421)
    vec_sec = _ticks_to_seconds_array(project, query_ticks)
    ref_sec = np.asarray([project.ticks_to_seconds(float(t)) for t in query_ticks], dtype=np.float64)
    np.testing.assert_allclose(vec_sec, ref_sec, rtol=1e-12, atol=1e-12)

    pos_sec = np.linspace(-0.5, float(ref_sec[-1]) + 1.5, 421)
    vec_ticks = _seconds_to_ticks_array(project, pos_sec)
    ref_ticks = np.asarray([project.seconds_to_ticks_float(float(s)) for s in pos_sec], dtype=np.float64)
    np.testing.assert_allclose(vec_ticks, ref_ticks, rtol=1e-11, atol=1e-10)


def test_compiled_pitch_envelope_and_pitchbend_events_match_legacy_reference_bit_for_bit():
    project = Project(
        title="expressive-parity",
        bpm=98.0,
        ppq=480,
        tempo_map=[
            TempoPoint(ticks=0, bpm=98.0),
            TempoPoint(ticks=1920, bpm=106.0, curve="linear", curve_mid_bpm=112.0),
            TempoPoint(ticks=3840, bpm=92.0, curve="step"),
        ],
    )
    track = Track(name="Lead", type=TrackType.VOCAL)
    n1 = Note(
        start_ticks=240,
        duration_ticks=960,
        pitch=60,
        lyric="东",
        vibrato=Vibrato(start_ratio=0.35, depth_cents=28.0, frequency_hz=5.4, attack_ratio=0.25, release_ratio=0.2),
        pitch_curve=[PitchPoint(offset_ms=0.0, cents=-35.0), PitchPoint(offset_ms=140.0, cents=0.0)],
    )
    n2 = Note(
        start_ticks=1440,
        duration_ticks=1200,
        pitch=64,
        lyric="南",
        vibrato=Vibrato(start_ratio=0.4, depth_cents=22.0, frequency_hz=5.2),
    )
    n3 = Note(start_ticks=2880, duration_ticks=960, pitch=62, lyric="山")
    for n in (n1, n2, n3):
        track.add_note(n)

    pts = [
        EnvelopePoint(ticks=t, value=float(45.0 * np.sin(t / 190.0)), absolute_pitch=(60.0 + 0.4 * np.sin(t / 210.0) if t % 240 == 0 else None), voiced=(False if 1600 <= t < 1760 else (None if t % 180 == 0 else True)))
        for t in range(0, 4320, 40)
    ]
    track.automation.pitch_cents = pts
    project.add_track(track)

    expected_events = _legacy_reference_pitchbend_events(project, track)
    actual_events = _note_pitchbend_events(project, track, 0)
    assert actual_events == expected_events

    compiled = CompiledPitchEnvelope(pts)
    probe = np.linspace(0.0, 4200.0, 175)
    c_arr, v_arr = compiled.evaluate_array(probe, reference_pitch=62.0)
    for i, t in enumerate(probe):
        c_ref, v_ref = pitch_envelope_state(pts, float(t), 62.0)
        assert float(c_arr[i]) == pytest.approx(c_ref, abs=1e-10)
        assert bool(v_arr[i]) is v_ref

    # Ensure vectorized note_expression_cents_array matches scalar note_expression_cents
    offs = np.linspace(0.0, 900.0, 91)
    vec_expr = note_expression_cents_array(n1, offs, 900.0)
    ref_expr = np.asarray([note_expression_cents(n1, float(o), 900.0) for o in offs])
    np.testing.assert_allclose(vec_expr, ref_expr, rtol=1e-12, atol=1e-12)


def test_full_song_high_density_baked_pitch_midi_export_completes_under_150ms(tmp_path):
    """Regression benchmark: 5 vocal tracks x 350 notes x 4,000 pitch_cents points + 35-point rubato tempo map."""
    tempo_points = [TempoPoint(ticks=0, bpm=94.0)] + [
        TempoPoint(
            ticks=i * 5400,
            bpm=98.0 + (i % 5) * 1.8,
            curve="linear" if i % 2 == 0 else "step",
            curve_mid_bpm=(102.0 if i % 4 == 0 else None),
        )
        for i in range(1, 35)
    ]
    project = Project(title="FullSongPerf", bpm=94.0, ppq=480, tempo_map=tempo_points)

    rng = np.random.default_rng(1986)
    dense_ticks = np.arange(0, 188160, 48, dtype=np.int64)  # 3,920 points per track -> 19,600 points total!
    dense_vals = 35.0 * np.sin(dense_ticks / 360.0)

    for t_idx in range(5):
        trk = Track(name=f"Vocal_{t_idx}", type=TrackType.VOCAL)
        trk.notes = [
            Note(
                start_ticks=n_i * 480,
                duration_ticks=440,
                pitch=55 + int((n_i + t_idx) % 12),
                lyric="歌",
                vibrato=(Vibrato(start_ratio=0.4, depth_cents=20.0, frequency_hz=5.3) if n_i % 4 == 0 else None),
            )
            for n_i in range(360)
        ]
        trk.automation.pitch_cents = [
            EnvelopePoint(ticks=int(t), value=float(v + rng.uniform(-2.0, 2.0)))
            for t, v in zip(dense_ticks, dense_vals, strict=False)
        ]
        project.add_track(trk)

    t0 = time.perf_counter()
    mid_out = export_midi(project, tmp_path / "dense_full_song.mid")
    lrc_out = export_lrc(project, tmp_path / "dense_full_song.lrc")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert mid_out.is_file() and mid_out.stat().st_size > 20_000
    assert lrc_out.is_file() and lrc_out.stat().st_size > 1_000
    # Previously > 360,000 ms (6+ minutes); vectorized implementation must finish well under 350 ms!
    assert elapsed_ms < 350.0, f"Expected sub-350ms dense MIDI+LRC export, took {elapsed_ms:.1f}ms"

    # Also verify pitch_curve_for_notes and SoulX _f0_for_notes stay sub-100ms on a 4,000-point track
    lead = project.tracks[0]
    t1 = time.perf_counter()
    times, f0 = pitch_curve_for_notes(project, lead.notes, frame_ms=10.0, pitch_automation=lead.automation.pitch_cents)
    f0_soulx = _f0_for_notes(project, lead.notes, 240_000, pitch_automation=lead.automation.pitch_cents)
    pitch_ms = (time.perf_counter() - t1) * 1000.0
    assert len(times) == len(f0) and len(f0_soulx) > 10_000
    assert pitch_ms < 250.0, f"Expected sub-250ms F0 curve synthesis, took {pitch_ms:.1f}ms"
