"""Comprehensive unit tests for unified musical unit parsing, conversion, and summaries."""
from __future__ import annotations

import pytest

from bdf_studio.core.chords import CHORD_QUALITIES
from bdf_studio.core.models import (
    AudioClip,
    Note,
    Project,
    TempoPoint,
    TimeSignature,
    TimeSignaturePoint,
    Track,
    TrackType,
)
from bdf_studio.core.musical_units import (
    annotate_human_units,
    build_project_summary,
    convert_musical_units,
    format_duration_musical,
    format_ticks_bar_beat,
    midi_to_pitch_name,
    normalize_clip_local_note_sequence,
    normalize_note_sequence,
    parse_chord_symbol,
    parse_clip_local_position_to_ticks,
    parse_delta_ticks,
    parse_duration_to_seconds,
    parse_duration_to_ticks,
    parse_pitch_class,
    parse_pitch_to_midi,
    parse_position_to_seconds,
    parse_position_to_ticks,
    parse_time_signature,
    project_ruler,
)


def _variable_project() -> Project:
    """4/4 bars 1-2, 3/4 bars 3-4, 6/8 bar 5+; 120 BPM bar 1, step 60 BPM at bar 2, linear ramp 60->120 across bar 3."""
    p = Project(
        title="Variable Test",
        ppq=480,
        bpm=120.0,
        time_signature=TimeSignature(numerator=4, denominator=4),
        signature_map=[
            TimeSignaturePoint(bar=2, numerator=3, denominator=4),  # 1-based bar 3
            TimeSignaturePoint(bar=4, numerator=6, denominator=8),  # 1-based bar 5
        ],
        tempo_map=[
            TempoPoint(ticks=1920, bpm=60.0, curve="step"),
            TempoPoint(ticks=3840, bpm=60.0, curve="step"),
            TempoPoint(ticks=5280, bpm=120.0, curve="linear", curve_mid_bpm=80.0),
        ],
    )
    track = Track(name="Lead", type=TrackType.VOCAL, language="zh")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.add_note(Note(start_ticks=480, duration_ticks=720, pitch=66, lyric="好"))
    p.tracks.append(track)
    return p


def test_pitch_parsing_and_formatting_roundtrip() -> None:
    assert parse_pitch_to_midi("C-1") == 0
    assert parse_pitch_to_midi("C4") == 60
    assert parse_pitch_to_midi("c4") == 60
    assert parse_pitch_to_midi("A4") == 69
    assert parse_pitch_to_midi("F#4") == 66
    assert parse_pitch_to_midi("Gb4") == 66
    assert parse_pitch_to_midi("F♯4") == 66
    assert parse_pitch_to_midi("E♭5") == 75
    assert parse_pitch_to_midi("E#4") == 65
    assert parse_pitch_to_midi("Cb4") == 59
    assert parse_pitch_to_midi("F##4") == 67
    assert parse_pitch_to_midi("G9") == 127
    assert parse_pitch_to_midi(60) == 60
    assert parse_pitch_to_midi("64") == 64

    for midi in range(128):
        name = midi_to_pitch_name(midi)
        assert parse_pitch_to_midi(name) == midi
        flat_name = midi_to_pitch_name(midi, prefer_flats=True)
        assert parse_pitch_to_midi(flat_name) == midi

    for bad in (True, False, -1, 128, 60.5, "", "H4", "C10", "C-2", "C"):
        with pytest.raises(ValueError):
            parse_pitch_to_midi(bad)  # type: ignore[arg-type]


def test_pitch_class_and_chord_symbol_parsing() -> None:
    assert parse_pitch_class("C") == 0
    assert parse_pitch_class("C#") == 1
    assert parse_pitch_class("Db") == 1
    assert parse_pitch_class("B♭") == 10
    assert parse_pitch_class(11) == 11
    assert parse_pitch_class("6") == 6

    cases = [
        ("C", (0, "major", None)),
        ("Am", (9, "minor", None)),
        ("G7", (7, "dominant7", None)),
        ("Fmaj7", (5, "major7", None)),
        ("CM7", (0, "major7", None)),
        ("Dm7", (2, "minor7", None)),
        ("F#m7/C#", (6, "minor7", 1)),
        ("Bdim", (11, "diminished", None)),
        ("Caug", (0, "augmented", None)),
        ("Dsus2", (2, "sus2", None)),
        ("Gsus4", (7, "sus4", None)),
        ("C6", (0, "major6", None)),
        ("Am6", (9, "minor6", None)),
        ("Bm7b5", (11, "half_diminished7", None)),
        ("Bø7", (11, "half_diminished7", None)),
        ("C#dim7", (1, "diminished7", None)),
        ("G7sus4", (7, "dominant7sus4", None)),
        ("Cadd9", (0, "add9", None)),
        ("Amadd9", (9, "minor_add9", None)),
        ("G9", (7, "dominant9", None)),
        ("Fmaj9/A", (5, "major9", 9)),
        ("Em9", (4, "minor9", None)),
    ]
    seen_qualities = set()
    for symbol, expected in cases:
        parsed = parse_chord_symbol(symbol)
        assert parsed == expected
        seen_qualities.add(parsed[1])
    assert seen_qualities == set(CHORD_QUALITIES)

    with pytest.raises(ValueError):
        parse_chord_symbol("Hmaj7")
    with pytest.raises(ValueError):
        parse_chord_symbol("C/G/E")


def test_time_signature_parsing() -> None:
    assert parse_time_signature("4/4") == (4, 4)
    assert parse_time_signature("3/4") == (3, 4)
    assert parse_time_signature("6/8") == (6, 8)
    assert parse_time_signature({"numerator": 7, "denominator": 8}) == (7, 8)
    with pytest.raises(ValueError):
        parse_time_signature("4/3")
    with pytest.raises(ValueError):
        parse_time_signature("0/4")


def test_variable_meter_and_tempo_ramp_positions() -> None:
    p = _variable_project()
    # Bar 1-2: 4/4 (1920 ticks/bar), Bar 3-4: 3/4 (1440 ticks/bar), Bar 5+: 6/8 (6*240 = 1440 ticks/bar)
    assert parse_position_to_ticks("1:1", p) == 0
    assert parse_position_to_ticks("2:1", p) == 1920
    assert parse_position_to_ticks("3:1", p) == 3840
    assert parse_position_to_ticks("4:1", p) == 3840 + 1440  # 5280
    assert parse_position_to_ticks("5:1", p) == 3840 + 2880  # 6720
    assert parse_position_to_ticks("5:2", p) == 6720 + 240  # eighth-note beat in 6/8!
    assert parse_position_to_ticks("1:2:3", p) == 480 + 240  # beat 2, 16th-sub 3 = 720
    assert parse_position_to_ticks("bar 3 beat 2.5", p) == 3840 + 720
    assert parse_position_to_ticks("4 beats", p) == 1920
    assert parse_position_to_ticks("960t", p) == 960

    # Round-trip bar:beat formatting across all three meters
    for pos in ("1:1", "1:3.5", "2:4", "3:1", "3:2.5", "4:3", "5:1", "5:6"):
        t = parse_position_to_ticks(pos, p)
        assert format_ticks_bar_beat(t, p) == pos

    # Beat out of range for 3/4 bar 3 must fail loudly
    with pytest.raises(ValueError, match="3/4"):
        parse_position_to_ticks("3:4", p)

    # Seconds round-trip across step + curved linear tempo ramp
    bar4_sec = p.ticks_to_seconds(5280)
    assert parse_position_to_seconds("4:1", p) == pytest.approx(bar4_sec, abs=1e-6)
    assert abs(parse_position_to_ticks(f"{bar4_sec:.6f}s", p) - 5280) <= 1
    assert parse_position_to_seconds("500ms", p) == pytest.approx(0.5, abs=1e-9)


def test_durations_and_deltas_across_meters_and_tempos() -> None:
    p = _variable_project()
    assert parse_duration_to_ticks("1/1", p) == 1920
    assert parse_duration_to_ticks("1/2", p) == 960
    assert parse_duration_to_ticks("1/4", p) == 480
    assert parse_duration_to_ticks("1/4.", p) == 720
    assert parse_duration_to_ticks("1/4..", p) == 840
    assert parse_duration_to_ticks("1/8", p) == 240
    assert parse_duration_to_ticks("1/8t", p) == 160
    assert parse_duration_to_ticks("1/16", p) == 120
    assert parse_duration_to_ticks("1/2+1/8", p) == 1200
    assert parse_duration_to_ticks("dotted quarter", p) == 720
    assert parse_duration_to_ticks("eighth triplet", p) == 160
    assert format_duration_musical(720, p) == "1/4."
    assert format_duration_musical(160, p) == "1/8t"

    # Variable-meter bar spans: 2 bars starting at bar 2 = bar 2 (4/4=1920) + bar 3 (3/4=1440) = 3360
    assert parse_duration_to_ticks("2 bars", p, start_ticks=1920) == 1920 + 1440
    # 1 second at bar 1 (120 BPM) = 960 ticks; 1 second at bar 2 (60 BPM) = 480 ticks
    assert parse_duration_to_ticks("1s", p, start_ticks=0) == 960
    assert parse_duration_to_ticks("1s", p, start_ticks=1920) == 480
    assert parse_duration_to_seconds("1/4", p, start_ticks=0) == pytest.approx(0.5, abs=1e-6)
    assert parse_duration_to_seconds("1/4", p, start_ticks=1920) == pytest.approx(1.0, abs=1e-6)

    # Signed deltas
    assert parse_delta_ticks("+1 bar", p, reference_ticks=3840) == 1440
    assert parse_delta_ticks("-2 beats", p) == -960
    assert parse_delta_ticks("-480t", p) == -480


def test_sequential_note_and_rest_expansion() -> None:
    p = _variable_project()
    seq = normalize_note_sequence(
        [
            {"duration": "1/4", "pitch": "C4", "lyric": "风"},
            {"duration": "1/8", "pitch": "E4", "lyric": "起"},
            {"rest": "1/8"},
            {"duration": "1/2", "pitch": "G4", "lyric": "了"},
            {"start": "2:1", "end": "2:3", "pitch": "A4", "lyric": "呀"},
        ],
        p,
        default_start="1:1",
    )
    assert [(n["start_ticks"], n["duration_ticks"], n["pitch"], n["lyric"]) for n in seq] == [
        (0, 480, 60, "风"),
        (480, 240, 64, "起"),
        (960, 960, 67, "了"),
        (1920, 960, 69, "呀"),
    ]


def test_ruler_convert_summary_and_annotations() -> None:
    p = _variable_project()
    ruler = project_ruler(p, start_bar=1, bar_count=5)
    assert [b["time_signature"] for b in ruler["bars"]] == ["4/4", "4/4", "3/4", "3/4", "6/8"]

    conv = convert_musical_units(
        p,
        positions=["1:1", "3:1", "5:2"],
        durations=["1/4.", "1 bar"],
        pitches=["F#4", 60],
        chords=["F#m7/C#"],
        reference_position="3:1",
        include_ruler=True,
        bar_count=4,
    )
    assert conv["positions"][1]["ticks"] == 3840
    assert conv["durations"][1]["ticks"] == 1440  # bar 3 is 3/4!
    assert conv["pitches"][0]["midi"] == 66
    assert conv["pitches"][1]["pitch_name"] == "C4"
    assert conv["chords"][0]["root"] == 6 and conv["chords"][0]["bass_pc"] == 1
    assert len(conv["ruler"]["bars"]) == 4

    summary = build_project_summary(p)
    assert summary["id"] == p.id
    assert summary["tracks"][0]["note_count"] == 2
    assert summary["tracks"][0]["notes_preview"][1]["pitch_name"] == "F#4"
    assert summary["tracks"][0]["notes_preview"][1]["bar_beat"] == "1:2"

    enriched = annotate_human_units(
        {"start_ticks": 480, "duration_ticks": 720, "pitch": 66, "root": 6, "quality": "minor7", "bass_pc": 1},
        p,
    )
    assert enriched["bar_beat"] == "1:2"
    assert enriched["end_bar_beat"] == "1:3.5"
    assert enriched["pitch_name"] == "F#4"
    assert enriched["chord_name"] == "F#m7/C#"


def test_clip_local_position_and_annotation_semantics() -> None:
    p = _variable_project()
    # Bar 3 starts at 3840 ticks and uses 3/4 (1440 ticks/bar), bar 4 uses 3/4, bar 5 uses 6/8
    assert parse_clip_local_position_to_ticks("1:1", p, clip_start_ticks=3840) == 0
    assert parse_clip_local_position_to_ticks("2:1", p, clip_start_ticks=3840) == 1440
    assert parse_clip_local_position_to_ticks("3:1", p, clip_start_ticks=3840) == 2880

    midi_seq = normalize_clip_local_note_sequence(
        [
            {"start": "1:1", "duration": "1/4", "pitch": "C4"},
            {"start": "2:1", "duration": "1/4", "pitch": "E4"},
        ],
        p,
        clip_start_ticks=3840,
    )
    assert [(n["start_ticks"], n["duration_ticks"], n["pitch"]) for n in midi_seq] == [
        (0, 480, 60),
        (1440, 480, 64),
    ]

    annotated_midi_clip = annotate_human_units(
        {
            "id": "mclip_1",
            "start_ticks": 3840,
            "duration_ticks": 2880,
            "notes": [
                {"id": "n1", "start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 90},
                {"id": "n2", "start_ticks": 1440, "duration_ticks": 480, "pitch": 64, "velocity": 90},
            ],
            "controller_curves": {},
        },
        p,
    )
    assert annotated_midi_clip["bar_beat"] == "3:1"
    assert annotated_midi_clip["notes"][0]["bar_beat"] == "3:1"
    assert annotated_midi_clip["notes"][0]["start_s"] == pytest.approx(p.ticks_to_seconds(3840), abs=1e-4)
    assert annotated_midi_clip["notes"][0]["pitch_name"] == "C4"
    assert annotated_midi_clip["notes"][1]["bar_beat"] == "4:1"
    assert annotated_midi_clip["notes"][1]["pitch_name"] == "E4"

    annotated_chord_clip = annotate_human_units(
        {
            "id": "cclip_1",
            "start_ticks": 6720,  # 5:1 (6/8 = 1440 ticks/bar)
            "duration_ticks": 2880,
            "chords": [
                {"id": "c1", "start_ticks": 0, "duration_ticks": 1440, "root": 0, "quality": "major", "bass_pc": None},
                {"id": "c2", "start_ticks": 1440, "duration_ticks": 1440, "root": 7, "quality": "dominant7", "bass_pc": None},
            ],
        },
        p,
    )
    assert annotated_chord_clip["bar_beat"] == "5:1"
    assert annotated_chord_clip["chords"][0]["bar_beat"] == "5:1"
    assert annotated_chord_clip["chords"][0]["chord_name"] == "C"
    assert annotated_chord_clip["chords"][1]["bar_beat"] == "6:1"
    assert annotated_chord_clip["chords"][1]["chord_name"] == "G7"


def test_rest_conflict_non_midi_pitch_and_unknown_audio_clip_duration() -> None:
    p = _variable_project()

    with pytest.raises(ValueError, match="start"):
        normalize_note_sequence([{"rest": "1/4", "start": "1:1", "start_ticks": 960}], p)
    with pytest.raises(ValueError, match="duration"):
        normalize_note_sequence([{"rest": "1/4", "duration": "1/4", "duration_ticks": 480}], p)

    # Non-MIDI pitch fields (speech/sound pitch shift) must not be mislabeled as MIDI note names
    speech_res = annotate_human_units({"pitch": 0, "mode": "speech_generate"}, p)
    assert "pitch_name" not in speech_res
    sound_res = annotate_human_units({"pitch": 3, "prompt": "rain"}, p)
    assert "pitch_name" not in sound_res

    # AudioClip with unknown duration_ticks=None must display duration_s=None, not 0.0
    audio_track = Track(name="Vox Audio", type=TrackType.AUDIO)
    audio_track.clips.append(
        AudioClip(path="dummy.wav", start_ticks=0, duration_ticks=None, label="Take 1")
    )
    p.tracks.append(audio_track)
    summary = build_project_summary(p)
    audio_summary = next(t for t in summary["tracks"] if t["id"] == audio_track.id)
    assert audio_summary["audio_clips_preview"][0]["duration_s"] is None
