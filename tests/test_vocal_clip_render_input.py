import pytest

from bdf_studio.core.expression import envelope_value
from bdf_studio.core.models import (
    Breath,
    EnvelopePoint,
    Note,
    Phoneme,
    Project,
    TempoPoint,
    Track,
    VocalClip,
)
from bdf_studio.core.vocal_rendering import (
    ClipLocalRenderUnsupported,
    breaths_outside_clip_render_spans,
    build_vocal_clip_render_input,
    build_vocal_clip_render_plan,
)


def make_clip_track(start=480):
    project = Project(title="clip input", ppq=480, bpm=120)
    track = project.add_track(Track(name="Lead"))
    clip = VocalClip(start_ticks=start, duration_ticks=960)
    track.vocal_clips = [clip]
    first = Note(start_ticks=start, duration_ticks=480, pitch=60, lyric="你", clip_id=clip.id)
    second = Note(start_ticks=start + 480, duration_ticks=480, pitch=64, lyric="好", clip_id=clip.id)
    track.notes = [first, second]
    return project, track, clip


def test_clip_local_input_translates_plain_linear_tempo_exactly():
    project, track, clip = make_clip_track(480)
    project.tempo_map = [TempoPoint(ticks=960, bpm=60, curve="linear")]
    spec = build_vocal_clip_render_input(project, track, clip)
    assert spec.project.bpm == pytest.approx(project.bpm_at(480))
    assert spec.project.normalized_tempo_map()[1].ticks == 480
    for local_tick in (0, 120, 240, 480, 960):
        expected = project.seconds_between_ticks(480, 480 + local_tick)
        assert spec.project.ticks_to_seconds(local_tick) == pytest.approx(expected, abs=1e-9)
    assert [note.start_ticks for note in spec.track.notes] == [0, 480]
    assert spec.track.notes[0].clip_id == clip.id
    assert spec.fingerprint


def test_clip_local_input_translates_step_tempo_exactly():
    project, track, clip = make_clip_track(960)
    project.tempo_map = [TempoPoint(ticks=960, bpm=60, curve="step")]
    spec = build_vocal_clip_render_input(project, track, clip)
    assert spec.project.bpm == 60
    assert spec.project.tempo_map == []
    assert spec.project.ticks_to_seconds(480) == pytest.approx(project.seconds_between_ticks(960, 1440))


def test_clip_local_input_localizes_only_owned_and_in_span_automation_and_breaths():
    project, track, clip = make_clip_track(480)
    clip.automation.dynamic = [
        EnvelopePoint(ticks=480, value=0.2),
        EnvelopePoint(ticks=960, value=0.8),
        EnvelopePoint(ticks=1440, value=1.0),
    ]
    track.automation.air = [EnvelopePoint(ticks=720, value=0.7)]
    track.breaths = [Breath(start_ticks=480, duration_ticks=120), Breath(start_ticks=1440, duration_ticks=120)]
    spec = build_vocal_clip_render_input(project, track, clip)
    assert [point.ticks for point in spec.track.automation.dynamic] == [0, 480, 960]
    assert [point.value for point in spec.track.automation.dynamic] == [0.2, 0.8, 1.0]
    assert [point.ticks for point in spec.track.automation.air] == [0, 240, 960]
    assert [point.value for point in spec.track.automation.air] == [0.7, 0.7, 0.7]
    assert [breath.start_ticks for breath in spec.track.breaths] == [0]


def test_clip_local_input_rejects_curved_tempo_cross_boundary_legacy_automation_and_initial_melisma():
    project, track, clip = make_clip_track(480)
    project.tempo_map = [TempoPoint(ticks=960, bpm=60, curve="linear", curve_mid_bpm=90)]
    spec = build_vocal_clip_render_input(project, track, clip)
    assert spec.project.tempo_map
    assert all(point.curve_mid_bpm is None for point in spec.project.tempo_map)

    project, track, clip = make_clip_track(480)
    project.tempo_map = [TempoPoint(ticks=1440, bpm=60, curve="linear", curve_mid_bpm=90)]
    spec = build_vocal_clip_render_input(project, track, clip)
    assert spec.project.ppq == project.ppq * 64
    assert [(note.start_ticks, note.duration_ticks) for note in spec.track.notes] == [(0, 480 * 64), (480 * 64, 480 * 64)]
    assert all(point.curve_mid_bpm is None for point in spec.project.tempo_map)

    project, track, clip = make_clip_track(480)
    track.automation.dynamic = [
        EnvelopePoint(ticks=0, value=0.2, curve="linear"),
        EnvelopePoint(ticks=960, value=0.8, curve="linear"),
    ]
    spec = build_vocal_clip_render_input(project, track, clip)
    assert [(point.ticks, point.value, point.curve) for point in spec.track.automation.dynamic] == [
        (0, pytest.approx(0.5), "linear"),
        (480, pytest.approx(0.8), "linear"),
        (960, pytest.approx(0.8), "linear"),
    ]
    for local_tick in [0, 120, 240, 479, 480, 720, 959]:
        assert envelope_value(spec.track.automation.dynamic, local_tick) == pytest.approx(
            envelope_value(track.automation.dynamic, 480 + local_tick), abs=1e-9
        )

    project, track, clip = make_clip_track(480)
    track.automation.dynamic = [
        EnvelopePoint(ticks=0, value=0.2, curve="step"),
        EnvelopePoint(ticks=960, value=0.8, curve="linear"),
    ]
    spec = build_vocal_clip_render_input(project, track, clip)
    assert spec.track.automation.dynamic[0].curve == "step"
    for local_tick in [0, 479, 480, 720, 959]:
        assert envelope_value(spec.track.automation.dynamic, local_tick) == pytest.approx(
            envelope_value(track.automation.dynamic, 480 + local_tick), abs=1e-9
        )

    project, track, clip = make_clip_track(480)
    track.automation.dynamic = [EnvelopePoint(ticks=0, value=0.3), EnvelopePoint(ticks=0, value=0.4)]
    with pytest.raises(ClipLocalRenderUnsupported, match="duplicate same-tick"):
        build_vocal_clip_render_input(project, track, clip)

    project, track, clip = make_clip_track(480)
    track.notes[0].lyric = "-"
    with pytest.raises(ClipLocalRenderUnsupported, match="melisma continuation"):
        build_vocal_clip_render_input(project, track, clip)


def test_clip_start_clip_automation_overrides_carried_legacy_boundary_value():
    project, track, clip = make_clip_track(480)
    track.automation.dynamic = [
        EnvelopePoint(ticks=0, value=0.2, curve="linear"),
        EnvelopePoint(ticks=1920, value=0.8, curve="linear"),
    ]
    clip.automation.dynamic = [EnvelopePoint(ticks=480, value=0.9, curve="linear")]
    spec = build_vocal_clip_render_input(project, track, clip)
    assert [point.ticks for point in spec.track.automation.dynamic] == [0, 960]
    assert spec.track.automation.dynamic[0].value == pytest.approx(0.9)
    assert spec.track.automation.dynamic[1].value == pytest.approx(5 / 6)
    assert envelope_value(spec.track.automation.dynamic, 0) == pytest.approx(0.9)
    assert envelope_value(spec.track.automation.dynamic, 480) == pytest.approx((0.9 + 5 / 6) / 2)


def test_cross_boundary_envelope_matches_combined_effective_values_on_boundary_grid_and_random_ticks():
    import random

    rng = random.Random(32701)
    for case in range(12):
        project, track, clip = make_clip_track(480)
        curve = "step" if case % 3 == 1 else "linear"
        legacy_ticks = sorted(rng.sample(range(0, 1920), 5))
        track.automation.dynamic = [
            EnvelopePoint(ticks=tick, value=rng.random(), curve=curve if index % 2 == 0 else "linear")
            for index, tick in enumerate(legacy_ticks)
        ]
        clip.automation.dynamic = [
            EnvelopePoint(ticks=480 + rng.randrange(0, 960), value=rng.random(), curve=curve)
            for _ in range(3)
        ]
        spec = build_vocal_clip_render_input(project, track, clip)
        combined = sorted(
            [*track.automation.dynamic, *clip.automation.dynamic],
            key=lambda point: point.ticks,
        )
        probes = {0, 1, 479, 480, 959}
        probes.update(rng.randrange(0, 960) for _ in range(40))
        for local_tick in sorted(probes):
            assert envelope_value(spec.track.automation.dynamic, local_tick) == pytest.approx(
                envelope_value(combined, 480 + local_tick), abs=1e-9
            ), (case, local_tick)


def test_cross_type_same_tick_ordering_is_preserved_in_localized_envelopes():
    project, track, clip = make_clip_track(480)
    track.automation.dynamic = [
        EnvelopePoint(ticks=0, value=0.1),
        EnvelopePoint(ticks=480, value=0.2),
        EnvelopePoint(ticks=960, value=0.4),
        EnvelopePoint(ticks=1440, value=0.8),
    ]
    clip.automation.dynamic = [
        EnvelopePoint(ticks=480, value=0.9),
        EnvelopePoint(ticks=960, value=0.7),
    ]
    spec = build_vocal_clip_render_input(project, track, clip)
    assert [(point.ticks, point.value) for point in spec.track.automation.dynamic] == [
        (0, 0.9),
        (480, 0.7),
        (960, 0.8),
    ]
    expected = [
        EnvelopePoint(ticks=480, value=0.9),
        EnvelopePoint(ticks=960, value=0.7),
        EnvelopePoint(ticks=1440, value=0.8),
    ]
    for local_tick in [0, 1, 479, 480, 481, 959]:
        assert envelope_value(spec.track.automation.dynamic, local_tick) == pytest.approx(
            envelope_value(expected, 480 + local_tick), abs=1e-9
        )


def test_cross_clip_melisma_seed_allows_clip_local_rendering_and_invalidates_fingerprint():
    project = Project(title="clip melisma", ppq=480, bpm=120)
    track = project.add_track(Track(name="Lead"))
    first_clip = VocalClip(start_ticks=0, duration_ticks=480)
    second_clip = VocalClip(start_ticks=480, duration_ticks=480)
    track.vocal_clips = [first_clip, second_clip]
    source = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=first_clip.id)
    source.phonemes = [Phoneme(symbol="n", start_ms=-45, duration_ms=45), Phoneme(symbol="i", start_ms=0, duration_ms=300, is_vowel=True)]
    continuation = Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="-", clip_id=second_clip.id)
    track.notes = [source, continuation]

    specs = build_vocal_clip_render_plan(project, track)
    assert len(specs) == 2
    assert specs[1].continuation_seed == {
        "lyric": "你",
        "language": "zh",
        "phoneme_symbols": ["n", "i"],
    }
    seeded_fingerprint = specs[1].fingerprint
    assert seeded_fingerprint != specs[0].fingerprint

    source.lyric = "好"
    changed = build_vocal_clip_render_plan(project, track)[1]
    assert changed.continuation_seed["lyric"] == "好"
    assert changed.fingerprint != seeded_fingerprint


def test_clip_render_plan_covers_active_clips_and_rejects_orphans():
    project, track, first = make_clip_track(0)
    second = VocalClip(start_ticks=1920, duration_ticks=480)
    track.vocal_clips.append(second)
    note = Note(start_ticks=1920, duration_ticks=480, pitch=67, lyric="呀", clip_id=second.id)
    track.notes.append(note)
    specs = build_vocal_clip_render_plan(project, track)
    assert [spec.clip.id for spec in specs] == [first.id, second.id]
    assert {spec.clip.id for spec in specs} == {first.id, second.id}

    orphan = Note(start_ticks=2880, duration_ticks=480, pitch=69, lyric="啦", clip_id=None)
    track.notes.append(orphan)
    with pytest.raises(ClipLocalRenderUnsupported, match="orphan"):
        build_vocal_clip_render_plan(project, track)


def test_breath_outside_active_clip_shell_is_global_overlay_not_clip_input():
    project, track, clip = make_clip_track(0)
    breath = Breath(start_ticks=clip.end_ticks, duration_ticks=120)
    track.breaths = [breath]
    specs = build_vocal_clip_render_plan(project, track)
    assert len(specs) == 1
    assert specs[0].track.breaths == []
    assert [item.id for item in breaths_outside_clip_render_spans(track, specs)] == [breath.id]

    fingerprint = specs[0].fingerprint
    breath.intensity = 1.8
    changed_specs = build_vocal_clip_render_plan(project, track)
    assert changed_specs[0].fingerprint == fingerprint

    breath.start_ticks = clip.start_ticks + 240
    moved_specs = build_vocal_clip_render_plan(project, track)
    assert moved_specs[0].fingerprint != fingerprint
    assert [item.start_ticks for item in moved_specs[0].track.breaths] == [240]
    assert breaths_outside_clip_render_spans(track, moved_specs) == []
