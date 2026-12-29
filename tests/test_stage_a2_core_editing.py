"""Stage A2 regression tests for core editing, arrangement, phonemes, platform utils, and importers."""
from __future__ import annotations

import inspect
import os
from pathlib import Path
from unittest.mock import patch

import mido
import numpy as np
import pytest

from bdf_studio.core import breath as breath_mod
from bdf_studio.core import crossfade as crossfade_mod
from bdf_studio.core import (
    editing,
    expression,
    japanese_kanji,
    midi_clips,
    partial_clips,
    phonemes,
    platform_utils,
    pronunciation,
    video_composer,
)
from bdf_studio.core.freeze import FrozenTrackLockError
from bdf_studio.core.models import (
    AudioClip,
    Breath,
    EnvelopePoint,
    FrozenTrackState,
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Note,
    Phoneme,
    Project,
    TimedLyric,
    Track,
    TrackType,
    VocalClip,
    WarpMarker,
)
from bdf_studio.core.payload_validation import coerce_vocal_paste_notes
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.templates import LocalTemplateLibrary
from bdf_studio.engines.diffsinger_phonemes import (
    DsPhonemeResources,
    resolve_note_diffsinger_phonemes,
)
from bdf_studio.importers.midi import import_midi
from bdf_studio.importers.musicxml import import_musicxml
from bdf_studio.importers.svp import MAX_SVP_FILE_BYTES, import_svp
from bdf_studio.importers.ufdata import MAX_UFDATA_FILE_BYTES, import_ufdata


def test_note_pitch_modulation_rejects_bool():
    with pytest.raises(ValueError):
        Note.model_validate({"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "啊", "pitch_modulation": True})
    with pytest.raises(ValueError, match="pitch_modulation"):
        coerce_vocal_paste_notes([{"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "啊", "pitch_modulation": True}])


def test_editing_rollbacks_locked_split_cross_clip_merge_dup_cc_and_delete_touch():
    p = Project(title="Edit", bpm=120, ppq=480)
    t = p.add_track(Track(name="Lead", language="zh"))
    c1 = VocalClip(name="C1", start_ticks=0, duration_ticks=480)
    c2 = VocalClip(name="C2", start_ticks=480, duration_ticks=480)
    t.vocal_clips = [c1, c2]
    n1 = Note(
        start_ticks=0,
        duration_ticks=480,
        pitch=60,
        lyric="啊",
        clip_id=c1.id,
        phonemes=[Phoneme(symbol="a", start_ms=0.0, duration_ms=500.0, is_vowel=True, locked=True)],
    )
    n2 = Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="好", clip_id=c2.id)
    t.notes = [n1, n2]

    first, second = editing.split_note_object(p, t, n1, 240)
    assert first.phonemes[0].locked is True
    assert second.phonemes[0].locked is True

    with pytest.raises(ValueError, match="different vocal clips"):
        editing.merge_notes(p, t.id, [n1.id, n2.id])

    # update_note rollback on overlap failure
    with pytest.raises(ValueError):
        editing.update_note(p, t.id, n1.id, {"start_ticks": 300})
    assert t.note(n1.id).start_ticks == 0

    # split_note rollback on validate_project failure
    with patch("bdf_studio.core.editing.validate_project", side_effect=ValueError("forced")):
        with pytest.raises(ValueError, match="forced"):
            editing.split_note(p, t.id, n1.id, 240)
    assert len(t.notes) == 2

    # duplicate_track remints MidiControlPoint.id
    mt = p.add_track(Track(name="Piano", type=TrackType.MIDI))
    cc = MidiControlPoint(tick=0, value=64)
    mt.midi_clips = [MidiClip(name="M1", start_ticks=0, duration_ticks=480, notes=[MidiNote(start_ticks=0, duration_ticks=240, pitch=60)], controller_curves={"cc1": [cc]})]
    dup = editing.duplicate_track(p, mt.id)
    assert dup.midi_clips[0].controller_curves["cc1"][0].id != cc.id

    # delete_track updates project.updated_at
    p.updated_at = 1.0
    editing.delete_track(p, dup.id)
    assert p.updated_at > 1.0


def test_set_automation_lane_isolates_disabled_vocal_clips():
    p = Project(title="Auto", bpm=120, ppq=480)
    t = p.add_track(Track(name="Lead", language="zh"))
    c1 = VocalClip(name="C1", start_ticks=0, duration_ticks=480, disabled=False)
    c2 = VocalClip(name="C2", start_ticks=480, duration_ticks=480, disabled=True)
    c2.automation.air = [EnvelopePoint(ticks=600, value=0.9)]
    t.vocal_clips = [c1, c2]

    editing.set_automation_lane(
        p,
        t.id,
        "air",
        [
            {"ticks": 200, "value": 0.4},
            {"ticks": 480, "value": 0.7},
            {"ticks": 1200, "value": 0.6},
        ],
    )
    assert [(pt.ticks, pt.value) for pt in c1.automation.air] == [(200, 0.4)]
    assert [(pt.ticks, pt.value) for pt in c2.automation.air] == [(600, 0.9)]
    assert [(pt.ticks, pt.value) for pt in t.automation.air] == [(480, 0.7), (1200, 0.6)]


def test_partial_clips_and_ripple_delete_invariants():
    p = Project(title="Arr", bpm=120, ppq=480)
    at = p.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(
        path="fake.wav",
        start_ticks=0,
        duration_ticks=3840,
        warp_markers=[WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=2.0, target_seconds=2.0)],
        beat_times=[0.0, 0.5, 1.0, 1.5, 2.0],
        transcribed_lyrics=[TimedLyric(text="hello", start=0.0, end=1.0)],
    )
    at.clips = [clip]

    piece = partial_clips._audio_piece(p, clip, 480, 1920, fresh=True)
    assert len(piece.warp_markers) == 1
    assert piece.warp_markers[0].target_seconds == pytest.approx(1.5)
    assert piece.beat_times == [0.0, 0.5, 1.0, 1.5]

    editing.ripple_delete_time_range(p, 480, 1440)
    at_after = p.tracks[0]
    assert len(at_after.clips) == 2
    left_c, right_c = at_after.clips
    assert [m.target_seconds for m in left_c.warp_markers] == [0.0]
    assert [m.target_seconds for m in right_c.warp_markers] == [0.5]
    assert right_c.transcribed_lyrics == []

    # Vocal clip split clears index 0 cache; resize shrink cleans breaths; expand leaves orphan note unswallowed
    p2 = Project(title="VocalClip", bpm=120, ppq=480)
    vt1 = p2.add_track(Track(name="V1", language="zh"))
    p2.add_track(Track(name="V2", language="zh"))
    vc = VocalClip(name="VC", start_ticks=0, duration_ticks=1920, render_path="old.wav", render_fingerprint="fp", render_revision=3, render_preroll_seconds=0.5)
    vc.automation.dynamic = [EnvelopePoint(ticks=240, value=0.8)]
    vt1.vocal_clips = [vc]
    vt1.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=vc.id),
        Note(start_ticks=2400, duration_ticks=480, pitch=62, lyric="好", clip_id=None),
    ]
    vt1.breaths = [Breath(start_ticks=1500, duration_ticks=120)]

    split_objs = partial_clips._split_vocal_clip_objects_at_range(vt1, 480, 960)
    assert split_objs[0].render_path is None
    assert split_objs[0].render_revision == 0

    partial_clips.resize_vocal_clip(p2, vt1.id, vc.id, 0, 1200)
    assert len(vt1.breaths) == 0

    partial_clips.resize_vocal_clip(p2, vt1.id, vc.id, 0, 3000)
    orphan = next(n for n in vt1.notes if n.start_ticks == 2400)
    assert orphan.clip_id is None

    # Duplicate preserves automation and breaths
    p3 = Project(title="Dup", bpm=120, ppq=480)
    tv = p3.add_track(Track(name="V", language="zh"))
    vc3 = VocalClip(name="VC", start_ticks=0, duration_ticks=960)
    vc3.automation.dynamic = [EnvelopePoint(ticks=240, value=0.75)]
    tv.vocal_clips = [vc3]
    tv.notes = [Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=vc3.id)]
    tv.breaths = [Breath(start_ticks=500, duration_ticks=120)]
    partial_clips.duplicate_arrangement_time_range(p3, [], [tv.id], 0, 960)
    assert len(tv.breaths) == 2
    assert any(b.start_ticks == 1460 for b in tv.breaths)
    assert any(pt.ticks == 1200 for c in tv.vocal_clips for pt in c.automation.dynamic)

    # Vertical move carries breaths and track-level automation
    p4 = Project(title="Vert", bpm=120, ppq=480)
    s1 = p4.add_track(Track(name="S1", language="zh"))
    s2 = p4.add_track(Track(name="S2", language="zh"))
    svc = VocalClip(name="VC", start_ticks=0, duration_ticks=960)
    s1.vocal_clips = [svc]
    s1.notes = [Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=svc.id)]
    s1.breaths = [Breath(start_ticks=500, duration_ticks=120)]
    s1.automation.dynamic = [EnvelopePoint(ticks=300, value=0.85)]
    partial_clips.move_vocal_note_ranges_vertical(p4, [s1.id], 0, 960, 0, 1)
    assert len(s1.breaths) == 0 and len(s2.breaths) == 1
    assert len(s1.automation.dynamic) == 0 and len(s2.automation.dynamic) == 1

    # Frozen track raises on set_clip_time_range_disabled
    p5 = Project(title="Frz", bpm=120, ppq=480)
    ft = p5.add_track(Track(name="F", type=TrackType.AUDIO))
    ft.frozen = FrozenTrackState(audio_path="f.wav", audio_clip_id="clip_frz", duration_ticks=480, source_hash="abc", context_hash="ctx")
    with pytest.raises(FrozenTrackLockError):
        partial_clips.set_clip_time_range_disabled(p5, 0, 480, True)


def test_crossfade_midi_split_expression_and_breath_guards():
    p = Project(title="DSP", bpm=120, ppq=480)
    at = p.add_track(Track(name="A", type=TrackType.AUDIO))
    ca = AudioClip(path="a.wav", start_ticks=0, duration_ticks=960)
    cb = AudioClip(path="b.wav", start_ticks=480, duration_ticks=960)
    at.clips = [ca, cb]
    assert crossfade_mod.crossfade_gain_at(at, ca, 961) == 0.0

    mt = p.add_track(Track(name="M", type=TrackType.MIDI))
    mc = MidiClip(name="MC", start_ticks=0, duration_ticks=960)
    mt.midi_clips = [mc]
    with pytest.raises(ValueError, match="integer"):
        midi_clips.split_midi_clip(p, mc.id, 100.5)  # type: ignore[arg-type]

    vt = p.add_track(Track(name="V", language="zh"))
    vt.automation.falsetto = [EnvelopePoint(ticks=0, value=0.8), EnvelopePoint(ticks=480, value=0.8)]
    for length in (1, 5, 9):
        buf = np.zeros((length, 1), dtype=np.float32)
        out, applied = expression.apply_falsetto_envelope(buf, 48000, p, vt)
        assert applied is True and out.shape == buf.shape

    vt.vocal_clips = [VocalClip(name="Disabled", start_ticks=0, duration_ticks=960, disabled=True)]
    vt.breaths = [Breath(start_ticks=240, duration_ticks=240)]
    rng = np.random.default_rng(7)
    donor_ref = (rng.standard_normal(24000) * 0.2).astype(np.float32)
    _, res = breath_mod.apply_breath_events(np.zeros((48000, 1), dtype=np.float32), 48000, p, vt, reference_audio=donor_ref, reference_sample_rate=48000)
    assert res.applied == 0 and len(res.skipped) == 1


def test_phonemes_japanese_cantonese_and_frozen_pronunciation():
    res = DsPhonemeResources(
        phoneme_to_id={"n": 1, "ei": 2, "h": 3, "ou": 4},
        language_to_id={"yue": 1},
        entries_by_lang={"yue": {"nei5": ["n", "ei"], "hou2": ["h", "ou"]}},
        _loaded_langs={"yue"},
    )
    with pytest.raises(phonemes.PhonemeError, match="jyutping_override"):
        resolve_note_diffsinger_phonemes(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你好"), "yue", res, jyutping_override="nei5")

    with patch.object(japanese_kanji, "_get_pykakasi", return_value=None):
        assert japanese_kanji.convert_japanese_kanji_to_hiragana("上手") == "じょうず"
        assert japanese_kanji.convert_japanese_kanji_to_hiragana("下手") == "へた"

    assert phonemes.japanese_moras("空へ") == ["so", "ra", "e"]
    assert phonemes.japanese_moras("君は") == ["ki", "mi", "wa"]

    with pytest.raises(phonemes.PhonemeError, match="monotonically"):
        phonemes.build_timed_phonemes_from_symbols(["a", "i"], 200.0, offsets_ms=[50.0, 20.0])
    with pytest.raises(phonemes.PhonemeError, match="exceeds"):
        phonemes.build_timed_phonemes_from_symbols(["a"], 50.0, offsets_ms=[100.0])

    en = phonemes._rule_based_english("rock'n'roll")
    assert en.count("k") == 1 and en.count("l") == 1
    tiny = phonemes.timed_phonemes([phonemes.PhonemeToken("k", False), phonemes.PhonemeToken("a", True)], 0.1)
    assert tiny[0].start_ms >= -0.1 and tiny[0].duration_ms <= 0.1

    p = Project(title="FrzP", bpm=120, ppq=480)
    vt = p.add_track(Track(name="V", language="zh"))
    n = vt.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="行"))
    vt.frozen = FrozenTrackState(audio_path="f.wav", audio_clip_id="clip_frz", duration_ticks=480, source_hash="h", context_hash="ctx")
    with pytest.raises(FrozenTrackLockError):
        pronunciation.apply_manual_phoneme_override(p, vt.id, n.id, ["a"])


def test_platform_utils_templates_project_store_video_composer_and_importers(tmp_path: Path, monkeypatch):
    # PLAT-08/09 & RDEP-01/07
    assert inspect.signature(platform_utils.atomic_write_text).parameters["fsync"].default is True
    monkeypatch.setenv("bdf_studio_custom_probe_flag", "yes")
    assert platform_utils.env_get("CUSTOM_PROBE_FLAG") == "yes"

    src = tmp_path / "src.txt"
    dst = tmp_path / "dst.txt"
    src.write_text("new", encoding="utf-8")
    dst.write_text("old", encoding="utf-8")
    with patch.object(platform_utils, "is_windows", return_value=True):
        with patch("os.replace", side_effect=PermissionError("locked")):
            real_rename = os.rename

            def _rename(a, b):
                if Path(a) == src:
                    raise PermissionError("blocked")
                return real_rename(a, b)

            with patch("os.rename", side_effect=_rename):
                with pytest.raises(PermissionError):
                    platform_utils.atomic_replace(src, dst, retries=0)
    backups = list(tmp_path.glob(".dst.txt.*.old"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == "old"

    # TPL-06
    tlib = LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances")
    stale = tmp_path / "templates" / ".tmp-crash"
    stale.mkdir()
    assert tlib.cleanup_stale_staging_dirs() == 1
    assert not stale.exists()

    # PCRUD-16
    store = ProjectStore(tmp_path / "projects")
    proj = store.create("Fast List")
    with patch.object(Project, "load", side_effect=AssertionError("list() must not call full Project.load")):
        rows = store.list()
    assert len(rows) == 1 and rows[0]["id"] == proj.id

    # VCOMP-06
    session = video_composer.create_video_composer_session(proj, "Cue")
    prepared = {"range_label": "full video", "duration_seconds": 5.0, "start_ticks": 0, "partial_video_overlap": False, "analysis": {"frames": 5}}
    with patch.object(video_composer, "save_video_composer_sessions", side_effect=RuntimeError("disk fail")):
        with pytest.raises(RuntimeError, match="disk fail"):
            video_composer.record_video_composer_generation(proj, session["id"], "cinematic", prepared, "job_1")
    assert video_composer.get_video_composer_session(proj, session["id"])["messages"] == []

    # PIMP-08 size guard
    big_uf = tmp_path / "big.ufdata"
    big_uf.write_text("{}", encoding="utf-8")
    fake_stat = os.stat_result((0o100644, 0, 0, 1, 0, 0, MAX_UFDATA_FILE_BYTES + 1, 0, 0, 0))
    with patch.object(Path, "stat", return_value=fake_stat):
        with pytest.raises(ValueError, match="maximum supported size"):
            import_ufdata(big_uf)
    big_svp = tmp_path / "big.svp"
    big_svp.write_text("{}", encoding="utf-8")
    fake_svp_stat = os.stat_result((0o100644, 0, 0, 1, 0, 0, MAX_SVP_FILE_BYTES + 1, 0, 0, 0))
    with patch.object(Path, "stat", return_value=fake_svp_stat):
        with pytest.raises(ValueError, match="maximum supported size"):
            import_svp(big_svp)

    # PIMP-14 Shift-JIS MIDI decoding
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    tr.append(mido.MetaMessage("track_name", name="歌声".encode("cp932").decode("latin-1"), time=0))
    tr.append(mido.MetaMessage("lyrics", text="あ".encode("cp932").decode("latin-1"), time=0))
    tr.append(mido.Message("note_on", note=60, velocity=90, time=0))
    tr.append(mido.Message("note_off", note=60, velocity=0, time=480))
    mid.tracks.append(tr)
    mid_path = tmp_path / "sjis.mid"
    mid.save(str(mid_path))
    sjis_track = import_midi(mid_path).tracks[0]
    assert (sjis_track.language, sjis_track.notes[0].lyric, sjis_track.notes[0].language) == ("ja", "あ", "ja")

    # SIMP-07 MusicXML 1-tick tie tolerance and slur handling
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="3.1">
  <part-list><score-part id="P1"><part-name>Vocal</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>480</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <note>
        <pitch><step>C</step><octave>4</octave></pitch>
        <duration>480</duration>
        <tie type="start"/>
        <notations><tied type="start"/><slur type="start" number="1"/></notations>
        <lyric number="1"><text>la</text></lyric>
      </note>
      <forward><duration>1</duration></forward>
      <note>
        <pitch><step>C</step><octave>4</octave></pitch>
        <duration>480</duration>
        <tie type="stop"/>
        <notations><tied type="stop"/><slur type="stop" number="1"/></notations>
      </note>
    </measure>
  </part>
</score-partwise>
"""
    xml_path = tmp_path / "tie_slur.musicxml"
    xml_path.write_text(xml, encoding="utf-8")
    imported = import_musicxml(xml_path)
    assert len(imported.tracks[0].notes) == 1
    assert "slur" in imported.tracks[0].notes[0].techniques
    assert imported.metadata["musicxml_import"]["slurs"] == 1
