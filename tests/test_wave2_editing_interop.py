from __future__ import annotations

import io
import json
import sys
import time
import types
import zipfile
from types import SimpleNamespace

import mido
import numpy as np
import pytest
import soundfile as sf
import yaml

from bdf_studio.core import audio_file_imports
from bdf_studio.core.bounce import bounce_track_in_place
from bdf_studio.core.chords import create_default_chord_clip, resize_chord_event
from bdf_studio.core.harmony import create_harmony_track, shift_harmony_pitch
from bdf_studio.core.midi_clips import (
    create_midi_clip,
    create_midi_track,
    replace_midi_clip_controller_curve,
    replace_midi_clip_notes,
    split_midi_clip,
    update_midi_clip,
    visible_midi_notes,
)
from bdf_studio.core.models import (
    AudioClip,
    EnvelopePoint,
    MidiClip,
    MidiNote,
    Note,
    Project,
    TimeSignature,
    TimeSignaturePoint,
    Track,
    TrackType,
    VocalClip,
    ensure_track_vocal_clip_integrity,
)
from bdf_studio.core.partial_clips import (
    _split_vocal_clip_objects_at_range,
    move_arrangement_time_range_vertical,
    move_vocal_note_range,
    resize_vocal_clip,
)
from bdf_studio.core.phonemes import (
    VOWEL_CANONICAL,
    VOWEL_CHARS,
    PhonemeError,
    PhonemeToken,
    _is_vowel,
    english_tokens,
    japanese_moras,
    mandarin_tokens,
    timed_phonemes,
)
from bdf_studio.core.pronunciation import (
    PronunciationError,
    apply_pronunciation_override,
)
from bdf_studio.core.score_range import _slice_envelope, slice_project_score_range
from bdf_studio.core.vocal_imports import (
    _copy_imported_pitch_automation,
    place_imported_vocal_midi_project,
)
from bdf_studio.exporters.abc_score import export_flash_lyrics, project_to_abc
from bdf_studio.exporters.midi_lrc import _lrc_time, export_lrc, export_midi
from bdf_studio.exporters.ufdata import export_ufdata
from bdf_studio.importers.audio import audio_to_midi_notes
from bdf_studio.importers.midi import import_midi
from bdf_studio.importers.musicxml import import_musicxml
from bdf_studio.importers.svp import import_svp


def test_child_clips_01_split_and_move_translate_localize_clip_automation():
    project = Project(title="ClipAuto", bpm=120, ppq=480)
    track = project.add_track(Track(name="Lead"))
    track.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"),
        Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="好"),
        Note(start_ticks=960, duration_ticks=960, pitch=64, lyric="吗"),
    ]
    ensure_track_vocal_clip_integrity(track, project.ppq)
    clip = track.vocal_clips[0]
    clip.automation.pitch_cents = [
        EnvelopePoint(ticks=240, value=100.0),
        EnvelopePoint(ticks=1440, value=-200.0),
    ]
    clip.automation.dynamic = [
        EnvelopePoint(ticks=0, value=0.2),
        EnvelopePoint(ticks=1920, value=0.8),
    ]

    split_clips = _split_vocal_clip_objects_at_range(track, 480, 960)
    assert [(c.start_ticks, c.duration_ticks) for c in split_clips] == [(0, 480), (480, 480), (960, 960)]
    for piece in split_clips:
        for point in piece.automation.pitch_cents:
            assert piece.start_ticks <= point.ticks <= piece.end_ticks
        for point in piece.automation.dynamic:
            assert piece.start_ticks <= point.ticks <= piece.end_ticks
    assert [(p.ticks, round(p.value, 2)) for p in split_clips[1].automation.pitch_cents] == [(480, 40.0), (960, -80.0)]

    move_vocal_note_range(project, track.id, 480, 960, 1920)
    ordered = sorted(track.vocal_clips, key=lambda c: c.start_ticks)
    assert [(c.start_ticks, c.duration_ticks) for c in ordered] == [(0, 480), (960, 960), (2400, 480)]
    moved_shell = ordered[2]
    assert [(p.ticks, round(p.value, 2)) for p in moved_shell.automation.pitch_cents] == [(2400, 40.0), (2880, -80.0)]
    assert [(p.ticks, round(p.value, 4)) for p in moved_shell.automation.dynamic] == [(2400, 0.35), (2880, 0.5)]


def test_child_clips_02_vertical_arrangement_move_moves_and_splits_vocal_shells(tmp_path):
    project = Project(title="MixedVertical", bpm=120, ppq=480)
    lead = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    harmony = project.add_track(Track(name="Harmony", type=TrackType.VOCAL))
    audio_a = project.add_track(Track(name="Audio A", type=TrackType.AUDIO))
    audio_b = project.add_track(Track(name="Audio B", type=TrackType.AUDIO))
    wav = tmp_path / "stub.wav"
    sf.write(wav, np.zeros((4800, 1), dtype=np.float32), 48000)
    audio_a.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=960))

    lead.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"),
        Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="好"),
    ]
    ensure_track_vocal_clip_integrity(lead, project.ppq)
    orig_clip = lead.vocal_clips[0]
    orig_clip.automation.pitch_cents = [
        EnvelopePoint(ticks=240, value=100.0),
        EnvelopePoint(ticks=720, value=-100.0),
    ]

    result = move_arrangement_time_range_vertical(project, [audio_a.id], [lead.id], 480, 960, 480, 1)
    assert result["vocal_notes_moved"] == 1
    assert result["audio_clips_moved"] == 1
    assert [(c.start_ticks, c.duration_ticks) for c in audio_a.clips] == [(0, 480)]
    assert [(c.start_ticks, c.duration_ticks) for c in audio_b.clips] == [(960, 480)]
    assert [(c.start_ticks, c.duration_ticks) for c in lead.vocal_clips] == [(0, 480)]
    assert [(n.start_ticks, n.clip_id) for n in lead.notes] == [(0, lead.vocal_clips[0].id)]
    assert [(c.start_ticks, c.duration_ticks) for c in harmony.vocal_clips] == [(960, 480)]
    assert [(n.start_ticks, n.clip_id) for n in harmony.notes] == [(960, harmony.vocal_clips[0].id)]
    assert [(p.ticks, round(p.value, 2)) for p in harmony.vocal_clips[0].automation.pitch_cents] == [(960, 0.0), (1200, -100.0)]


def test_child_clips_03_resize_vocal_clip_interpolates_boundary_automation():
    project = Project(title="ResizeAuto", bpm=120, ppq=480)
    track = project.add_track(Track(name="Lead"))
    track.notes = [Note(start_ticks=240, duration_ticks=960, pitch=60, lyric="你")]
    ensure_track_vocal_clip_integrity(track, project.ppq)
    clip = track.vocal_clips[0]
    clip.automation.pitch_cents = [
        EnvelopePoint(ticks=300, value=100.0),
        EnvelopePoint(ticks=600, value=-100.0),
        EnvelopePoint(ticks=1080, value=140.0),
    ]

    resize_vocal_clip(project, track.id, clip.id, 480, 960)
    resized = track.vocal_clips[0]
    assert [(p.ticks, round(p.value, 2)) for p in resized.automation.pitch_cents] == [
        (480, -20.0),
        (600, -100.0),
        (960, 80.0),
    ]


def test_child_clips_04_and_05_score_range_envelope_and_signature_remap(tmp_path):
    pts = [
        EnvelopePoint(ticks=0, value=0.0, curve="step", voiced=True, absolute_pitch=60.0),
        EnvelopePoint(ticks=480, value=0.0, curve="step", voiced=False, absolute_pitch=64.0),
        EnvelopePoint(ticks=960, value=0.0, curve="step", voiced=True, absolute_pitch=67.0),
    ]
    sliced_pts = _slice_envelope(pts, 240, 960)
    assert [(p.ticks, p.absolute_pitch, p.voiced, p.curve) for p in sliced_pts] == [
        (0, 60.0, True, "step"),
        (240, 64.0, False, "step"),
        (720, 67.0, True, "step"),
    ]

    lin_pts = [
        EnvelopePoint(ticks=0, value=0.0, absolute_pitch=60.0),
        EnvelopePoint(ticks=960, value=100.0, absolute_pitch=68.0),
    ]
    sliced_lin = _slice_envelope(lin_pts, 240, 720)
    assert [(p.ticks, round(p.value, 2), round(p.absolute_pitch or 0.0, 2)) for p in sliced_lin] == [
        (0, 25.0, 62.0),
        (480, 75.0, 66.0),
    ]

    # CHILD-CLIPS-05: 4/4 (bar 0: 0..1920, bar 1: 1920..3840), 3/4 at bar 2 (3840..5280), 5/4 at bar 3 (5280..7680)
    project = Project(
        title="MeterSlice",
        bpm=120,
        ppq=480,
        time_signature=TimeSignature(numerator=4, denominator=4),
        signature_map=[
            TimeSignaturePoint(bar=2, numerator=3, denominator=4),
            TimeSignaturePoint(bar=3, numerator=5, denominator=4),
        ],
    )
    track = project.add_track(Track(name="Lead"))
    track.notes = [
        Note(start_ticks=1920, duration_ticks=480, pitch=60, lyric="你"),
        Note(start_ticks=4000, duration_ticks=480, pitch=62, lyric="好"),
    ]
    track.automation.pitch_cents = [
        EnvelopePoint(ticks=0, value=0.0, curve="step", absolute_pitch=60.0),
        EnvelopePoint(ticks=3840, value=0.0, curve="step", absolute_pitch=64.0),
        EnvelopePoint(ticks=6240, value=0.0, curve="step", absolute_pitch=67.0),
    ]

    sliced = slice_project_score_range(project, 1800, 6000)
    assert [(p.bar, p.numerator, p.denominator) for p in sliced.signature_map] == [(1, 3, 4), (2, 5, 4)]
    assert sliced.tracks[0].automation.pitch_cents[0].absolute_pitch == 60.0
    assert sliced.tracks[0].automation.pitch_cents[-1].ticks == 4200
    assert sliced.tracks[0].automation.pitch_cents[-1].absolute_pitch == 64.0
    uf_out = export_ufdata(sliced, tmp_path / "abs.ufdata")
    uf_payload = json.loads(uf_out.read_text(encoding="utf-8"))
    assert uf_payload["project"]["tracks"][0]["pitch"]["isAbsolute"] is True


def test_child_clips_06_split_midi_clip_preserves_hidden_trimmed_notes_and_curves():
    project = Project(title="MidiTrimSplit", ppq=480)
    track = create_midi_track(project, "Keys")
    clip = create_midi_clip(project, track.id, 0, 1920)
    replace_midi_clip_notes(project, clip.id, [
        {"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "velocity": 90},
        {"start_ticks": 480, "duration_ticks": 960, "pitch": 64, "velocity": 95},
        {"start_ticks": 1440, "duration_ticks": 480, "pitch": 67, "velocity": 100},
    ])
    replace_midi_clip_controller_curve(project, clip.id, "cc64", [
        {"tick": 0, "value": 0},
        {"tick": 960, "value": 127},
        {"tick": 1440, "value": 64},
        {"tick": 1920, "value": 0},
    ])
    update_midi_clip(project, clip.id, {"duration_ticks": 960})

    left, right = split_midi_clip(project, clip.id, 480)
    assert [(n.start_ticks, n.duration_ticks, n.pitch) for n in visible_midi_notes(left)] == [(0, 480, 60)]
    assert [(n.start_ticks, n.duration_ticks, n.pitch) for n in visible_midi_notes(right)] == [(0, 480, 64)]

    # Re-extending right restores both the sustained tail and the hidden trailing note/controllers.
    update_midi_clip(project, right.id, {"duration_ticks": 1440})
    assert [(n.start_ticks, n.duration_ticks, n.pitch) for n in visible_midi_notes(right)] == [
        (0, 960, 64),
        (960, 480, 67),
    ]
    cc_ticks = {p.tick: p.value for p in right.controller_curves["cc64"]}
    assert cc_ticks[960] == 64 and cc_ticks[1440] == 0


def test_child_routing_01_and_02_bounce_clears_stale_render_and_avoids_pcm24_clip(tmp_path):
    sr = 48000
    t = np.arange(sr, dtype=np.float32) / sr
    samples = (0.5 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)

    # CHILD-ROUTING-01: selected vocal clip bounce clears stale track.render_path
    project = Project(title="BounceRenderClear", bpm=120, ppq=480)
    vocal = project.add_track(Track(name="Vocal", type=TrackType.VOCAL))
    vc1 = VocalClip(name="Part 1", start_ticks=0, duration_ticks=960)
    vc2 = VocalClip(name="Part 2", start_ticks=1920, duration_ticks=960)
    vocal.vocal_clips = [vc1, vc2]
    vocal.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=vc1.id),
        Note(start_ticks=1920, duration_ticks=480, pitch=62, lyric="好", clip_id=vc2.id),
    ]
    stale_wav = tmp_path / "stale-whole.wav"
    sf.write(stale_wav, samples, sr)
    vc1_wav = tmp_path / "vc1.wav"
    sf.write(vc1_wav, samples, sr)
    vc2_wav = tmp_path / "vc2.wav"
    sf.write(vc2_wav, samples, sr)
    from bdf_studio.core.render_fingerprint import vocal_render_input_hash
    from bdf_studio.exporters.master import _track_audio_buffers

    vocal.render_path = str(stale_wav)
    vocal.render_revision = 3
    vocal.render_fingerprint = vocal_render_input_hash(project, vocal)

    source, _dest, _bounced, _out = bounce_track_in_place(
        project, vocal.id, tmp_path / "out", clip_id=vc1.id, destination="new_track", sample_rate=sr
    )
    assert source.render_path is None
    assert source.render_fingerprint is None
    assert source.render_revision == 0

    # Also verify replace bounce on single-clip vocal track does not replay stale render_path in master mix
    single_proj = Project(title="SingleBounce", bpm=120, ppq=480)
    sv = single_proj.add_track(Track(name="Vocal", type=TrackType.VOCAL))
    svc = VocalClip(name="Only", start_ticks=0, duration_ticks=960)
    sv.vocal_clips = [svc]
    sv.notes = [Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=svc.id)]
    sv.render_path = str(stale_wav)
    sv.render_revision = 2
    sv.render_fingerprint = vocal_render_input_hash(single_proj, sv)
    bounce_track_in_place(single_proj, sv.id, tmp_path / "out2", clip_id=svc.id, destination="replace", sample_rate=sr)
    assert sv.render_path is None
    assert len(_track_audio_buffers(single_proj, sv, sr)) == 1

    # CHILD-ROUTING-02: pre-fader source peak > 1.0 scales safely without hard clipping PCM24
    hot_proj = Project(title="HotBounce", bpm=120, ppq=480)
    audio_track = hot_proj.add_track(Track(name="Hot", type=TrackType.AUDIO))
    hot_src = tmp_path / "hot.wav"
    sf.write(hot_src, (0.6 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32), sr)
    clip = AudioClip(path=str(hot_src), start_ticks=0, duration_ticks=960, gain_db=12.0)
    audio_track.clips.append(clip)
    _src, _dst, bounced_clip, bounced_wav = bounce_track_in_place(
        hot_proj, audio_track.id, tmp_path / "hot-out", clip_id=clip.id, destination="replace", sample_rate=sr
    )
    data, _ = sf.read(bounced_wav, always_2d=True)
    peak = float(np.max(np.abs(data)))
    rms = float(np.sqrt(np.mean(data ** 2)))
    assert peak <= 0.985
    assert peak / rms == pytest.approx(np.sqrt(2.0), rel=0.02)
    assert bounced_clip.processing_history[0]["peak_scaled_from"] > 2.0


def test_child_g2p_02_03_05_06_phonemes_classification_timing_english_and_japanese(monkeypatch):
    # CHILD-G2P-02
    assert {"æ", "ɚ"}.issubset(VOWEL_CANONICAL)
    assert {"æ", "ɚ"}.issubset(VOWEL_CHARS)
    assert _is_vowel("æ") is True
    assert _is_vowel("ɚ") is True
    assert _is_vowel("Y") is False
    assert _is_vowel("AE") is True
    assert _is_vowel("ER") is True
    yes_tokens = english_tokens("yes")
    assert yes_tokens[0].symbol == "y" and yes_tokens[0].is_vowel is False
    assert any(tok.is_vowel for tok in yes_tokens[1:])
    assert [tok.is_vowel for tok in mandarin_tokens("女")] == [False, True]
    assert [tok.is_vowel for tok in mandarin_tokens("雨")] == [True]

    # CHILD-G2P-03: short note duration < 120 ms does not overrun
    short = timed_phonemes([PhonemeToken("k", False), PhonemeToken("æ", True), PhonemeToken("t", False)], 50.0)
    assert short[0].start_ms == pytest.approx(-45.0)
    assert short[-1].start_ms + short[-1].duration_ms == pytest.approx(50.0, abs=1e-4)
    assert all(p.duration_ms > 0.0 for p in short)

    # CHILD-G2P-05: apostrophes with cmudict AND with rule-based fallback, plus explicit rejection
    for phrase in ("don't", "I'm", "it's", "don’t"):
        assert any(tok.is_vowel for tok in english_tokens(phrase))
    monkeypatch.setattr("bdf_studio.core.phonemes._cmudict", lambda: None)
    for phrase in ("don't", "I'm", "it's", "cat", "café", "Hügel"):
        toks = english_tokens(phrase)
        assert any(tok.is_vowel for tok in toks)
    for bad in ("hello 123", "hello 你好", "hello Привет", "'"):
        with pytest.raises(PhonemeError):
            english_tokens(bad)

    # CHILD-G2P-06: Japanese Hepburn 'tch' and macron long vowels
    assert japanese_moras("matcha") == ["ma", "cl", "cha"]
    assert japanese_moras("itchi") == ["i", "cl", "chi"]
    assert japanese_moras("tōkyō") == ["to", "o", "kyo", "o"]
    assert japanese_moras("kōhī") == ["ko", "o", "hi", "i"]
    assert japanese_moras("TŌKYŌ") == ["to", "o", "kyo", "o"]
    assert japanese_moras("to\u0304") == ["to", "o"]


def test_child_g2p_04_and_07_pronunciation_diffsinger_and_lookup_validation(tmp_path, monkeypatch):
    from bdf_studio.core.diffsinger_library import DiffSingerLibrary
    from bdf_studio.engines.diffsinger_phonemes import (
        load_voicebank_phoneme_resources,
        resolve_note_diffsinger_phonemes,
    )

    # Build minimal DiffSinger voicebank with hang & xing entries
    vb_dir = tmp_path / "vb_ds"
    vb_dir.mkdir(parents=True)
    (vb_dir / "phonemes.json").write_text(
        json.dumps({"SP": 0, "AP": 1, "zh/x": 2, "zh/i": 3, "zh/ng": 4, "zh/h": 5, "zh/ang": 6}),
        encoding="utf-8",
    )
    (vb_dir / "languages.json").write_text(json.dumps({"zh": 0}), encoding="utf-8")
    (vb_dir / "dsdict-zh.yaml").write_text(
        yaml.safe_dump({
            "symbols": [
                {"symbol": "zh/x", "type": "stop"},
                {"symbol": "zh/i", "type": "vowel"},
                {"symbol": "zh/ng", "type": "nasal"},
                {"symbol": "zh/h", "type": "stop"},
                {"symbol": "zh/ang", "type": "vowel"},
            ],
            "entries": [
                {"grapheme": "xing", "phonemes": ["zh/x", "zh/i", "zh/ng"]},
                {"grapheme": "hang", "phonemes": ["zh/h", "zh/ang"]},
            ],
        }),
        encoding="utf-8",
    )
    for model_name in ("acoustic.onnx", "linguistic.onnx", "dur.onnx", "pitch.onnx", "variance.onnx"):
        (vb_dir / model_name).write_bytes(b"FAKE")
    (vb_dir / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "acoustic.onnx",
            "linguistic": "linguistic.onnx",
            "dur": "dur.onnx",
            "pitch": "pitch.onnx",
            "variance": "variance.onnx",
            "phonemes": "phonemes.json",
            "languages": "languages.json",
        }),
        encoding="utf-8",
    )
    lib = DiffSingerLibrary(data_dir=tmp_path / "ds_data", voicebanks_dir=tmp_path)
    vb = lib.get_voicebank("vb_ds")
    monkeypatch.setattr("bdf_studio.core.diffsinger_library.DiffSingerLibrary", lambda: lib)

    project = Project(title="DSOverride", bpm=120)
    ds_track = project.add_track(Track(
        name="DS",
        type=TrackType.VOCAL,
        language="zh",
        vocal_engine="diffsinger",
        diffsinger_voicebank_id=vb.id,
    ))
    note = ds_track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="行"))
    # 'hang4' is unrenderable in SoulX, but valid for DiffSinger track
    updated = apply_pronunciation_override(project, ds_track.id, note.id, "hang4")
    assert [p.symbol for p in updated.phonemes] == ["zh/h", "zh/ang"]
    res = load_voicebank_phoneme_resources(vb)
    resolved_phones, is_rest = resolve_note_diffsinger_phonemes(updated, "zh", res)
    assert not is_rest and resolved_phones == ["zh/h", "zh/ang"]

    # CHILD-G2P-07: reject tone-less syllables and mismatched zh_/yue_ prefixes
    soulx_track = project.add_track(Track(name="SoulX", type=TrackType.VOCAL, language="zh", vocal_engine="soulx"))
    ma_note = soulx_track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="吗"))
    xing_note = soulx_track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="行"))
    with pytest.raises(PronunciationError):
        apply_pronunciation_override(project, soulx_track.id, ma_note.id, "ma")
    with pytest.raises(PronunciationError):
        apply_pronunciation_override(project, soulx_track.id, xing_note.id, "yue_hang2")
    yue_note = soulx_track.add_note(Note(start_ticks=960, duration_ticks=480, pitch=60, lyric="行", language="yue"))
    with pytest.raises(PronunciationError):
        apply_pronunciation_override(project, soulx_track.id, yue_note.id, "zh_haang4")
    with pytest.raises(PronunciationError):
        apply_pronunciation_override(project, soulx_track.id, yue_note.id, "haang")


def test_child_music_01_02_04_harmony_and_chords():
    # CHILD-MUSIC-01 & CHILD-MUSIC-04
    project = Project(title="HarmonyDS", bpm=120)
    source = project.add_track(Track(
        name="Lead",
        type=TrackType.VOCAL,
        language="ja",
        vocal_engine="diffsinger",
        diffsinger_voicebank_id="vb-123",
        diffsinger_vocoder_id="voc-456",
        diffsinger_speaker_mix={"spkA": 0.7, "spkB": 0.3},
        diffsinger_steps=32,
        diffsinger_depth=0.85,
        diffsinger_language="ja",
    ))
    source.add_note(Note(start_ticks=0, duration_ticks=480, pitch=124, lyric="さ"))
    source.add_note(Note(start_ticks=480, duration_ticks=480, pitch=5, lyric="く"))

    # Out-of-range pitch folding preserves pitch class instead of clamping to 127/0
    assert shift_harmony_pitch(124, "fifth_up", scale_root=0, scale_type="major") == 119
    assert shift_harmony_pitch(5, "octave_down") == 5
    with pytest.raises(ValueError, match="outside valid MIDI range"):
        shift_harmony_pitch(124, "fifth_up", scale_root=0, scale_type="major", out_of_range="raise")

    harmony = create_harmony_track(project, source.id, "fifth_up")
    assert harmony.vocal_engine == "diffsinger"
    assert harmony.diffsinger_voicebank_id == "vb-123"
    assert harmony.diffsinger_vocoder_id == "voc-456"
    assert harmony.diffsinger_speaker_mix == {"spkA": 0.7, "spkB": 0.3}
    assert harmony.diffsinger_steps == 32
    assert harmony.diffsinger_depth == pytest.approx(0.85)
    assert harmony.diffsinger_language == "ja"
    assert harmony.notes[0].pitch == 119
    assert harmony.notes[1].pitch == 12
    assert harmony.id in project.metadata.get("harmony_warnings", {})

    # CHILD-MUSIC-02: resize_chord_event can extend the final chord & progression cycle
    chord_proj = Project(title="ChordExtend", ppq=480)
    c1 = create_default_chord_clip(chord_proj, 0)
    c2 = create_default_chord_clip(chord_proj, c1.duration_ticks + 960)
    last_chord = sorted(c1.chords, key=lambda c: c.start_ticks)[-1]
    resized = resize_chord_event(chord_proj, c1.id, last_chord.id, last_chord.duration_ticks + 480)
    assert resized.duration_ticks == 480 * 5
    assert c1.duration_ticks == 480 * 17
    with pytest.raises(ValueError, match="may not overlap"):
        resize_chord_event(chord_proj, c1.id, last_chord.id, last_chord.duration_ticks + 960)
    assert c2.start_ticks >= c1.start_ticks + c1.duration_ticks


def test_childmidi_01_and_08_midi_import_signatures_and_overlapping_same_pitch(tmp_path):
    midi_path = tmp_path / "meters_and_overlap.mid"
    mid = mido.MidiFile(ticks_per_beat=480)
    meta = mido.MidiTrack()
    meta.append(mido.MetaMessage("time_signature", numerator=3, denominator=4, time=1920))
    meta.append(mido.MetaMessage("time_signature", numerator=6, denominator=8, time=1440))
    meta.append(mido.MetaMessage("end_of_track", time=0))
    notes_track = mido.MidiTrack()
    notes_track.append(mido.Message("note_on", channel=0, note=60, velocity=90, time=0))
    notes_track.append(mido.Message("note_on", channel=0, note=60, velocity=80, time=240))
    notes_track.append(mido.Message("note_off", channel=0, note=60, velocity=0, time=240))
    notes_track.append(mido.Message("note_off", channel=0, note=60, velocity=0, time=240))
    notes_track.append(mido.MetaMessage("end_of_track", time=0))
    mid.tracks.extend([meta, notes_track])
    mid.save(midi_path)

    imported = import_midi(midi_path, general_midi=True)
    # First signature was at tick 1920 (bar 1), so bar 0 stays 4/4
    assert (imported.time_signature.numerator, imported.time_signature.denominator) == (4, 4)
    assert [(p.bar, p.numerator, p.denominator) for p in imported.signature_map] == [(1, 3, 4), (2, 6, 8)]
    imported_notes = imported.tracks[0].midi_clips[0].notes
    assert [(n.start_ticks, n.duration_ticks, n.pitch) for n in imported_notes] == [
        (0, 480, 60),
        (240, 480, 60),
    ]


def test_childmidi_02_05_09_10_11_and_childsec_02_10_musicxml(tmp_path):
    xml = '''<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
 <part-list><score-part id="P1"><part-name>Vocal</part-name></score-part></part-list>
 <part id="P1">
  <measure number="1">
   <attributes><divisions>480</divisions></attributes>
   <sound tempo="108"/>
   <note><pitch><step>C</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><notations><tied type="start"/></notations><lyric><text>la</text></lyric></note>
   <backup><duration>480</duration></backup>
   <note><pitch><step>E</step><octave>3</octave></pitch><duration>480</duration><voice>2</voice></note>
   <note><pitch><step>E</step><octave>3</octave></pitch><duration>480</duration><voice>2</voice></note>
   <backup><duration>480</duration></backup>
   <note><pitch><step>C</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><notations><tied type="stop"/></notations></note>
  </measure>
  <measure number="2">
   <attributes>
    <time><beats>3</beats><beat-type>8</beat-type><beats>2</beats><beat-type>8</beat-type></time>
   </attributes>
   <note><pitch><step>D</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>ti</text></lyric></note>
  </measure>
  <measure number="3">
   <attributes>
    <time><beats>2+3</beats><beat-type>8</beat-type></time>
   </attributes>
   <note><pitch><step>E</step><octave>4</octave></pitch><duration>480</duration><voice>1</voice><lyric><text>do</text></lyric></note>
  </measure>
 </part>
</score-partwise>'''
    xml_path = tmp_path / "complex.musicxml"
    xml_path.write_text(xml, encoding="utf-8")
    proj = import_musicxml(xml_path, mode="midi")
    assert proj.bpm == pytest.approx(108.0)
    # Bar 0 stays default 4/4 since first <time> was in measure 2 (bar 1)
    assert (proj.time_signature.numerator, proj.time_signature.denominator) == (4, 4)
    assert [(p.bar, p.numerator, p.denominator) for p in proj.signature_map] == [(1, 5, 8), (2, 5, 8)]
    notes = proj.tracks[0].midi_clips[0].notes
    c4_notes = [n for n in notes if n.pitch == 60]
    assert len(c4_notes) == 1 and c4_notes[0].duration_ticks == 960

    # CHILDSEC-02: zip bomb & zip-slip checks on .mxl
    bomb_members = tmp_path / "many.mxl"
    with zipfile.ZipFile(bomb_members, "w") as zf:
        for i in range(300):
            zf.writestr(f"m{i}.xml", "<score-partwise/>")
    with pytest.raises(ValueError, match="member count"):
        import_musicxml(bomb_members)

    zip_slip = tmp_path / "slip.mxl"
    with zipfile.ZipFile(zip_slip, "w") as zf:
        zf.writestr("META-INF/container.xml", "<container><rootfiles><rootfile full-path='../evil.xml'/></rootfiles></container>")
        zf.writestr("score.musicxml", xml)
    with pytest.raises(ValueError, match="unsafe"):
        import_musicxml(zip_slip)

    bomb_size = tmp_path / "huge.mxl"
    with zipfile.ZipFile(bomb_size, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("META-INF/container.xml", "<container><rootfiles><rootfile full-path='big.musicxml'/></rootfiles></container>")
        zf.writestr("big.musicxml", " " * (65 * 1024 * 1024))
    with pytest.raises(ValueError, match="exceeds"):
        import_musicxml(bomb_size)

    # CHILDSEC-10: numeric overflow/non-finite divisions & duration raise ValueError
    inf_xml = tmp_path / "inf_div.musicxml"
    inf_xml.write_text(
        "<score-partwise><part-list><score-part id='P1'><part-name>V</part-name></score-part></part-list>"
        "<part id='P1'><measure number='1'><attributes><divisions>inf</divisions></attributes>"
        "<note><pitch><step>C</step><octave>4</octave></pitch><duration>480</duration></note></measure></part></score-partwise>",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        import_musicxml(inf_xml)

    huge_dur = tmp_path / "huge_dur.musicxml"
    huge_dur.write_text(
        "<score-partwise><part-list><score-part id='P1'><part-name>V</part-name></score-part></part-list>"
        "<part id='P1'><measure number='1'><attributes><divisions>480</divisions></attributes>"
        "<note><pitch><step>C</step><octave>4</octave></pitch><duration>1e400</duration></note></measure></part></score-partwise>",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        import_musicxml(huge_dur)


def test_childmidi_03_04_14_abc_exporter_and_flash_lyrics():
    project = Project(
        title="ABC Fixes",
        bpm=120,
        ppq=480,
        time_signature=TimeSignature(numerator=4, denominator=4),
        signature_map=[TimeSignaturePoint(bar=1, numerator=3, denominator=4)],
    )
    vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    vocal.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="春"),
        Note(start_ticks=480, duration_ticks=960, pitch=62, lyric="-"),
        Note(start_ticks=1440, duration_ticks=480, pitch=64, lyric="风"),
    ]
    midi_track = project.add_track(Track(name="Keys", type=TrackType.MIDI))
    midi_track.midi_clips = [
        MidiClip(
            name="Trimmed",
            start_ticks=0,
            duration_ticks=1920,
            notes=[
                MidiNote(start_ticks=0, duration_ticks=480, pitch=48, velocity=90),
                MidiNote(start_ticks=2400, duration_ticks=960, pitch=72, velocity=90),
            ],
        )
    ]

    abc_payload = project_to_abc(project, include_chords=False, include_ins=True)
    assert abc_payload["bar_count"] == 1
    assert "[M:3/4]" not in abc_payload["abc"]  # single 4/4 bar only
    assert "c'" not in abc_payload["abc"]  # hidden pitch 72 must not leak

    vocal.notes.append(Note(start_ticks=1920, duration_ticks=1440, pitch=65, lyric="吹"))
    abc_multi = project_to_abc(project, include_chords=False, include_ins=True)
    assert "[M:3/4]" in abc_multi["abc"]

    # CHILDMIDI-14: melisma '-' does not split "春风" across lines
    flash = export_flash_lyrics(project)
    assert "春风" in flash


def test_childmidi_06_audio_to_midi_uses_actual_integer_hop_duration(tmp_path, monkeypatch):
    sr = 22050
    frame_ms = 10.0
    # hop = int(22050 * 10 / 1000) = 220 -> actual frame duration = 220 / 22050 s
    total_frames = 1000
    f0 = np.full(total_frames, 440.0, dtype=float)
    voiced = np.ones(total_frames, dtype=bool)
    fake_librosa = types.ModuleType("librosa")
    fake_librosa.load = lambda path, sr=None, mono=True: (np.zeros(total_frames * 220, dtype=np.float32), 22050)
    fake_librosa.note_to_hz = lambda name: 100.0
    fake_librosa.pyin = lambda *args, **kwargs: (f0, voiced, None)
    monkeypatch.setitem(sys.modules, "librosa", fake_librosa)

    project = Project(bpm=120, ppq=480)
    notes = audio_to_midi_notes(tmp_path / "dummy.wav", project, frame_ms=frame_ms)
    assert len(notes) == 1
    expected_seconds = total_frames * (220 / float(sr))
    expected_ticks = project.seconds_to_ticks(expected_seconds)
    assert notes[0].duration_ticks == expected_ticks
    assert notes[0].pitch_curve[-1].offset_ms == pytest.approx((total_frames - 1) * (220 / float(sr)) * 1000.0, abs=0.01)


def test_childmidi_07_12_13_midi_and_lrc_exporters(tmp_path):
    # CHILDMIDI-13: LRC timestamp carry
    assert _lrc_time(59.996) == "[01:00.00]"
    assert _lrc_time(119.999) == "[02:00.00]"

    # CHILDMIDI-07 & CHILDMIDI-12
    project = Project(title="MultiTrack", bpm=120, ppq=480)
    t1 = project.add_track(Track(name="Lead", type=TrackType.VOCAL, midi_channel=None))
    t2 = project.add_track(Track(name="Duet", type=TrackType.VOCAL, midi_channel=0))
    t1.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="one"),
        Note(start_ticks=960, duration_ticks=480, pitch=62, lyric="three"),
    ]
    t2.notes = [
        Note(start_ticks=480, duration_ticks=480, pitch=64, lyric="two"),
    ]

    lrc_text = export_lrc(project, tmp_path / "out.lrc").read_text(encoding="utf-8")
    lyric_lines = [line for line in lrc_text.splitlines() if line.startswith("[0")]
    assert lyric_lines == ["[00:00.00]one", "[00:00.50]two", "[00:01.00]three"]

    mid_path = export_midi(project, tmp_path / "out.mid")
    mid = mido.MidiFile(mid_path)
    t1_channels = {msg.channel for msg in mid.tracks[1] if hasattr(msg, "channel")}
    t2_channels = {msg.channel for msg in mid.tracks[2] if hasattr(msg, "channel")}
    assert t2_channels == {0}
    assert t1_channels and t1_channels.isdisjoint(t2_channels)


def test_childsec_05_probe_audio_file_avoids_stderr_deadlock_and_times_out(tmp_path, monkeypatch):
    source = tmp_path / "sample.m4a"
    source.write_bytes(b"fake-m4a")

    monkeypatch.setattr(
        audio_file_imports.sf,
        "info",
        lambda _p: (_ for _ in ()).throw(RuntimeError("not soundfile")),
    )
    ffprobe_json = json.dumps({
        "format": {"duration": "1.0"},
        "streams": [{"codec_type": "audio", "sample_rate": "48000", "channels": 2}],
    })
    monkeypatch.setattr(
        audio_file_imports.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=ffprobe_json, stderr=""),
    )

    class _FakeDeadlockPopen:
        def __init__(self, *args, **kwargs):
            self.stdout = io.BytesIO(b"\x00\x00" * 48000 * 2)
            # > 128 KiB of invalid UTF-8 bytes in stderr
            self.stderr = io.BytesIO((b"\xffcorrupt warning line\n") * 8000)
            self.returncode = 0

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(audio_file_imports.subprocess, "Popen", _FakeDeadlockPopen)
    info = audio_file_imports.probe_audio_file(source, decode_exact=True)
    assert info["probe"] == "ffmpeg-decode"
    assert info["frames"] == 48000

    class _HangingStream:
        def __init__(self):
            self._closed = False

        def read(self, _n=-1):
            deadline = time.monotonic() + 2.0
            while not self._closed and time.monotonic() < deadline:
                time.sleep(0.01)
            return b""

        def close(self):
            self._closed = True

    class _FakeHangPopen:
        def __init__(self, *args, **kwargs):
            self.stdout = _HangingStream()
            self.stderr = io.BytesIO(b"hung\xff")
            self.returncode = None

        def wait(self, timeout=None):
            return -9

        def kill(self):
            self.returncode = -9
            self.stdout.close()

    monkeypatch.setattr(audio_file_imports, "FFMPEG_DECODE_PROBE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(audio_file_imports.subprocess, "Popen", _FakeHangPopen)
    with pytest.raises(ValueError, match="timed out"):
        audio_file_imports.probe_audio_file(source, decode_exact=True)


def test_childsec_06_vocal_import_ppq_downscale_clamps_and_deduplicates():
    imported = Project(title="HighPPQ", ppq=960)
    src = imported.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    src.notes = [Note(start_ticks=0, duration_ticks=960, pitch=60, lyric="你")]
    src.automation.pitch_cents = [
        EnvelopePoint(ticks=0, value=0.0),
        EnvelopePoint(ticks=958, value=50.0),
        EnvelopePoint(ticks=959, value=100.0),
        EnvelopePoint(ticks=960, value=0.0),
    ]
    dest = Project(title="LowPPQ", ppq=480)
    result = place_imported_vocal_midi_project(dest, imported, start_ticks=0)
    assert result["vocal_notes_imported"] == 1
    clip = dest.tracks[0].vocal_clips[0]
    assert all(clip.start_ticks <= p.ticks < clip.end_ticks for p in clip.automation.pitch_cents)

    # Also test _copy_imported_pitch_automation directly when shell cannot expand
    dest2 = Project(title="FixedShell", ppq=480)
    t2 = dest2.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    fixed_clip = VocalClip(name="Fixed", start_ticks=0, duration_ticks=480)
    t2.vocal_clips = [fixed_clip]
    pasted = [Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=fixed_clip.id)]
    t2.notes = pasted
    _copy_imported_pitch_automation(src, t2, pasted, 0.5, 0)
    ticks = [p.ticks for p in fixed_clip.automation.pitch_cents]
    assert len(ticks) == len(set(ticks))
    assert ticks == [0, 479]
    assert fixed_clip.automation.pitch_cents[-1].value == 0.0


def test_childsec_09_svp_guards_non_finite_and_overflow_values(tmp_path):
    base = {
        "version": 155,
        "time": {"meter": [{"index": 0, "numerator": 4, "denominator": 4}], "tempo": [{"position": 0, "bpm": 120.0}]},
        "tracks": [{
            "name": "Lead",
            "dispColor": "ff7c5cff",
            "mixer": {"gainDecibel": 10000.0, "pan": 0.0, "mute": False, "solo": False},
            "mainGroup": {"name": "main", "notes": [], "parameters": {}},
            "mainRef": {"groupID": "g", "blickOffset": 0, "pitchOffset": 0, "isInstrumental": False},
        }],
    }
    svp_overflow = tmp_path / "overflow.svp"
    svp_overflow.write_text(json.dumps(base), encoding="utf-8")
    with pytest.raises(ValueError, match="gainDecibel"):
        import_svp(svp_overflow)

    nan_text = json.dumps(base).replace("10000.0", "NaN")
    svp_nan = tmp_path / "nan.svp"
    svp_nan.write_text(nan_text, encoding="utf-8")
    with pytest.raises(ValueError, match="gainDecibel"):
        import_svp(svp_nan)
