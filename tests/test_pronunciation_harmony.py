import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from bdf_studio.core.harmony import (
    MAX_HARMONY_DELAY_TICKS,
    chord_event_at_tick,
    create_harmony_track,
    shift_harmony_pitch,
)
from bdf_studio.core.models import (
    ChordClip,
    ChordEvent,
    EnvelopePoint,
    Note,
    Project,
    Track,
    TrackType,
    UnisonVoice,
    ensure_track_vocal_clip_integrity,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.pronunciation import (
    PronunciationError,
    apply_pronunciation_override,
    pronunciation_candidates,
    reset_pronunciation_override,
)
from bdf_studio.core.render_fingerprint import vocal_render_input_hash


def make_note_project(title="pronunciation"):
    project = Project(title=title, bpm=120)
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    note = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="行"))
    return project, track, note


def test_bundled_soulx_phoneset_snapshot_matches_documented_upstream_copy():
    from pathlib import Path

    payload = (Path(__file__).resolve().parents[1] / "bdf_studio/resources/soulx_phone_set.json").read_bytes()
    assert hashlib.sha256(payload).hexdigest() == "1f28c4fdf8e9b68af42ef706b92b7fa86eb857555610ba271d84148776d5c3b8"
    assert len(json.loads(payload)) == 2820


def test_mandarin_candidates_are_real_heteronyms_with_syllable_tokens():
    candidates = pronunciation_candidates("行", "zh")
    syllables = [item["syllable"] for item in candidates]
    assert syllables[:3] == ["xing2", "hang2", "heng2"]
    assert {"xing4", "hang4"}.issubset(syllables)
    assert candidates[0]["is_default"] is True
    assert candidates[0]["label"] == "xíng"
    assert all(item["token"] == f"zh_{item['syllable']}" for item in candidates)
    assert candidates[-1]["syllable"] == "hang4"
    assert candidates[-1]["renderable"] is False
    assert all(item["renderable"] for item in candidates[:-1])
    assert all(item["source"] == "pypinyin heteronym dictionary" for item in candidates)

    assert [item["syllable"] for item in pronunciation_candidates("长", "zh")] == ["zhang3", "chang2"]
    assert [item["syllable"] for item in pronunciation_candidates("乐", "zh")] == ["le4", "yue4"]
    assert [item["syllable"] for item in pronunciation_candidates("重", "zh")][:2] == ["zhong4", "chong2"]
    green = pronunciation_candidates("绿", "zh")
    assert green[0]["syllable"] == "lu:4"
    assert green[0]["token"] == "zh_lu:4"
    assert green[0]["renderable"] is True


def test_cantonese_candidates_are_attested_and_keep_renderer_default_first():
    candidates = pronunciation_candidates("行", "yue")
    syllables = [item["syllable"] for item in candidates]
    assert syllables[0] == "hong6"
    assert {"hang4", "haang4", "hong4"}.issubset(syllables)
    assert len(syllables) == len(set(syllables))
    assert all(item["token"] == f"yue_{item['syllable']}" for item in candidates)
    assert next(item for item in candidates if item["syllable"] == "haang1")["renderable"] is False

    music = pronunciation_candidates("樂", "yue")
    assert music[0]["syllable"] == "lok6"
    assert "ngok6" in [item["syllable"] for item in music]
    assert [item["syllable"] for item in pronunciation_candidates("我", "yue")] == ["ngo5"]
    assert pronunciation_candidates("行", "mixed")[0]["token"] == "zh_xing2"
    assert pronunciation_candidates("行", "mixed-yue")[0]["token"] == "yue_hong6"


def test_pronunciation_candidate_validation_rejects_guessing():
    with pytest.raises(PronunciationError, match="exactly one Han"):
        pronunciation_candidates("行走", "zh")
    with pytest.raises(PronunciationError, match="exactly one Han"):
        pronunciation_candidates("A", "zh")
    with pytest.raises(PronunciationError, match="Mandarin or Cantonese"):
        pronunciation_candidates("行", "en")


def test_apply_and_reset_pronunciation_override_updates_timed_token_and_fingerprint():
    project, track, note = make_note_project()
    before = vocal_render_input_hash(project, track)

    updated = apply_pronunciation_override(project, track.id, note.id, "hang2")
    assert len(updated.phonemes) == 1
    phoneme = updated.phonemes[0]
    assert phoneme.symbol == "zh_hang2"
    assert phoneme.start_ms == pytest.approx(0.0)
    assert phoneme.duration_ms == pytest.approx(500.0)
    assert phoneme.is_vowel is True
    assert vocal_render_input_hash(project, track) != before

    # Token form is accepted for agent/API callers but must validate against the dictionary.
    updated = apply_pronunciation_override(project, track.id, note.id, "zh_xing4")
    assert updated.phonemes[0].symbol == "zh_xing4"
    with pytest.raises(PronunciationError, match="unavailable in the SoulX phoneset"):
        apply_pronunciation_override(project, track.id, note.id, "hang4")
    with pytest.raises(PronunciationError, match="not an attested"):
        apply_pronunciation_override(project, track.id, note.id, "la")

    reset = reset_pronunciation_override(project, track.id, note.id)
    assert reset.phonemes == []


def test_syllable_override_is_exactly_representable_in_soulx_score_tokens():
    from bdf_studio.engines.soulx import _soulx_tokens_for_note

    project, track, note = make_note_project()
    apply_pronunciation_override(project, track.id, note.id, "hang2")
    phoneset = {"<SP>", "zh_xing2", "zh_hang2", "yue_haang4"}
    assert _soulx_tokens_for_note(note, "zh", phoneset) == ["zh_hang2"]

    note.language = "yue"
    apply_pronunciation_override(project, track.id, note.id, "haang4")
    assert _soulx_tokens_for_note(note, "yue", phoneset) == ["yue_haang4"]


def test_mandarin_umlaut_lyrics_use_soulx_upstream_u_colon_tokens():
    from bdf_studio.engines.soulx import lyric_to_soulx_tokens

    phoneset = {"<SP>", "zh_nu:3", "zh_lu:4", "zh_lu:e4"}
    assert lyric_to_soulx_tokens("女绿略", "zh", phoneset) == ["zh_nu:3", "zh_lu:4", "zh_lu:e4"]
    project, track, note = make_note_project()
    note.lyric = "绿"
    updated = apply_pronunciation_override(project, track.id, note.id, "lv4")
    assert updated.phonemes[0].symbol == "zh_lu:4"


def test_per_note_language_selects_cantonese_dictionary():
    project, track, note = make_note_project()
    note.lyric = "行"
    note.language = "yue"
    updated = apply_pronunciation_override(project, track.id, note.id, "haang4")
    assert updated.phonemes[0].symbol == "yue_haang4"
    with pytest.raises(PronunciationError, match="not an attested"):
        apply_pronunciation_override(project, track.id, note.id, "hang2")


def make_harmony_project(with_chord=True):
    project = Project(title="harmony", bpm=120)
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    for index, pitch in enumerate([60, 64, 67]):
        track.add_note(Note(start_ticks=index * 480, duration_ticks=480, pitch=pitch, lyric="你"))
    if with_chord:
        project.chord_track.clips.append(ChordClip(
            start_ticks=0,
            duration_ticks=1440,
            chords=[ChordEvent(start_ticks=0, duration_ticks=1440, root=0, quality="major")],
        ))
    return project, track


def test_scale_diatonic_pitch_shift_preserves_third_and_fifth_quality():
    assert shift_harmony_pitch(60, "third_up", scale_root=0, scale_type="major") == 64
    assert shift_harmony_pitch(64, "third_up", scale_root=0, scale_type="major") == 67
    assert shift_harmony_pitch(67, "third_up", scale_root=0, scale_type="major") == 71
    assert shift_harmony_pitch(60, "third_down", scale_root=0, scale_type="major") == 57
    assert shift_harmony_pitch(64, "fifth_up", scale_root=0, scale_type="major") == 71
    assert shift_harmony_pitch(64, "fifth_down", scale_root=0, scale_type="major") == 57
    assert shift_harmony_pitch(69, "third_up", scale_root=9, scale_type="minor") == 72
    assert shift_harmony_pitch(61, "third_up", scale_root=0, scale_type="major") == 65  # chromatic passing tone fallback
    assert shift_harmony_pitch(60, "octave_up") == 72
    assert shift_harmony_pitch(60, "octave_down") == 48


def test_chord_aware_harmony_track_is_editable_nondestructive_and_delayed():
    project, source = make_harmony_project()
    source.unison_enabled = True
    source.unison_voices.append(UnisonVoice(voice_id="zero-shot-reference", gain=0.7))
    source.vocal_control_mode = "melody"
    source_effect_count = len(source.effects)
    original_notes = [(note.id, note.pitch, note.start_ticks, note.lyric) for note in source.notes]

    harmony = create_harmony_track(project, source.id, "third_up", delay_ticks=12, volume=0.7, scale_root=0, scale_type="major")
    assert project.tracks.index(harmony) == project.tracks.index(source) + 1
    assert harmony.type == TrackType.VOCAL
    assert harmony.volume == pytest.approx(0.7)
    assert harmony.name == "Lead +3rd"
    assert harmony.voice_id == source.voice_id
    assert len(harmony.effects) == source_effect_count
    assert [note.pitch for note in harmony.notes] == [64, 67, 71]
    assert [note.start_ticks for note in harmony.notes] == [12, 492, 972]
    assert [note.lyric for note in harmony.notes] == ["你", "你", "你"]
    assert all(note.id not in {item[0] for item in original_notes} for note in harmony.notes)
    assert all(note.clip_id in {clip.id for clip in harmony.vocal_clips} for note in harmony.notes)
    assert harmony.unison_enabled is True
    assert harmony.unison_voices[0].gain == pytest.approx(0.7)
    assert harmony.unison_voices[0].id != source.unison_voices[0].id
    assert harmony.vocal_control_mode == "melody"
    assert harmony.render_path is None and harmony.render_fingerprint is None
    assert all(clip.render_path is None and clip.render_fingerprint is None for clip in harmony.vocal_clips)
    assert [(note.id, note.pitch, note.start_ticks, note.lyric) for note in source.notes] == original_notes


def test_harmony_validation_preserves_per_note_language_phonemes():
    project, source = make_harmony_project()
    source.notes[0].language = "yue"
    source.notes[0].phonemes = []
    harmony = create_harmony_track(project, source.id, "third_up")
    assert [phoneme.symbol for phoneme in harmony.notes[0].phonemes] == ["n", "ɛː", "i"]


def test_harmony_copies_and_shifts_clip_and_legacy_automation_without_dropping_expression():
    project, source = make_harmony_project()
    ensure_track_vocal_clip_integrity(source, project.ppq)
    assert source.vocal_clips
    source_clip = source.vocal_clips[0]
    source_clip.automation.dynamic.append(EnvelopePoint(ticks=100, value=0.7))
    source.automation.pitch_cents.append(EnvelopePoint(ticks=120, value=25.0))
    source.automation.volume.append(EnvelopePoint(ticks=130, value=0.5))

    harmony = create_harmony_track(project, source.id, "octave_up", delay_ticks=12)
    copied_clip = next(clip for clip in harmony.vocal_clips if clip.id == harmony.notes[0].clip_id)
    assert [point.ticks for point in copied_clip.automation.dynamic] == [112]
    # Legacy track-global Vocal Control migrates into the delayed harmony clip, while
    # mixer-style volume remains track-level because clip ownership does not cover it.
    assert [point.ticks for point in copied_clip.automation.pitch_cents] == [132]
    assert harmony.automation.pitch_cents == []
    assert [point.ticks for point in harmony.automation.volume] == [142]

    source.automation.pitch_cents.append(EnvelopePoint(ticks=150, value=0.0, absolute_pitch=72))
    conservative = create_harmony_track(project, source.id, "octave_down", delay_ticks=12)
    assert conservative.automation.pitch_cents == []
    assert all(not clip.automation.pitch_cents for clip in conservative.vocal_clips)


def test_harmony_fallback_scale_and_loop_chord_lookup():
    project, source = make_harmony_project(with_chord=False)
    harmony = create_harmony_track(project, source.id, "third_up", scale_root=9, scale_type="minor")
    # In A minor, C is a chromatic passing tone (+4), E is diatonic to G, G to B.
    assert [note.pitch for note in harmony.notes] == [64, 67, 71]

    looped = Project(title="looped", bpm=120)
    track = looped.add_track(Track(name="Lead", type=TrackType.VOCAL))
    track.add_note(Note(start_ticks=960, duration_ticks=240, pitch=64, lyric="你"))
    looped.chord_track.clips.append(ChordClip(
        start_ticks=0,
        duration_ticks=480,
        loop_count=2,
        chords=[ChordEvent(start_ticks=0, duration_ticks=480, root=0, quality="major")],
    ))
    chord = chord_event_at_tick(looped, 960)
    assert chord is not None and chord.root == 0
    assert shift_harmony_pitch(64, "third_up", chord=chord) == 67

    offset = Project(title="offset", bpm=120)
    offset.chord_track.clips.append(ChordClip(
        start_ticks=480,
        duration_ticks=480,
        chords=[
            ChordEvent(start_ticks=0, duration_ticks=240, root=0, quality="major"),
            ChordEvent(start_ticks=240, duration_ticks=240, root=9, quality="minor"),
        ],
    ))
    assert chord_event_at_tick(offset, 479) is None
    assert chord_event_at_tick(offset, 480).quality == "major"
    assert chord_event_at_tick(offset, 720).quality == "minor"
    assert chord_event_at_tick(offset, 960) is None


@pytest.mark.parametrize(("quality", "third_up", "fifth_up"), [
    ("major", 64, 67),
    ("minor", 63, 67),
    ("dominant7", 64, 67),
    ("diminished", 63, 66),
    ("sus2", 64, 67),
    ("minor7", 63, 67),
    ("diminished7", 63, 66),
    ("sus4", 64, 67),
    ("augmented", 64, 68),
])
def test_documented_chord_quality_scale_mappings(quality, third_up, fifth_up):
    chord = ChordEvent(start_ticks=0, duration_ticks=480, root=0, quality=quality)
    assert shift_harmony_pitch(60, "third_up", chord=chord) == third_up
    assert shift_harmony_pitch(60, "fifth_up", chord=chord) == fifth_up


def test_harmony_minor_chord_quality_and_exact_octaves():
    minor_chord = ChordEvent(start_ticks=0, duration_ticks=480, root=9, quality="minor")
    assert shift_harmony_pitch(69, "third_up", chord=minor_chord) == 72
    dominant = ChordEvent(start_ticks=0, duration_ticks=480, root=7, quality="dominant7")
    assert shift_harmony_pitch(67, "third_up", chord=dominant) == 71
    assert shift_harmony_pitch(67, "octave_down", chord=dominant) == 55


def test_harmony_validation_is_bounded_and_atomic():
    project, source = make_harmony_project()
    original_count = len(project.tracks)
    with pytest.raises(ValueError, match="vocal track"):
        audio = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
        create_harmony_track(project, audio.id, "third_up")
    assert len(project.tracks) == original_count + 1  # only the explicitly added audio track remains
    with pytest.raises(ValueError, match="delay"):
        create_harmony_track(project, source.id, "third_up", delay_ticks=MAX_HARMONY_DELAY_TICKS + 1)
    with pytest.raises(ValueError, match="volume"):
        create_harmony_track(project, source.id, "third_up", volume=1.2)
    with pytest.raises(ValueError, match="scale type"):
        create_harmony_track(project, source.id, "third_up", scale_type="whole_tone")
    assert len(project.tracks) == original_count + 1

    overlapping_project, overlapping_source = make_harmony_project()
    overlapping_source.notes[1].start_ticks = overlapping_source.notes[0].start_ticks
    count_before = len(overlapping_project.tracks)
    with pytest.raises(ValueError, match="overlap"):
        create_harmony_track(overlapping_project, overlapping_source.id, "third_up")
    assert len(overlapping_project.tracks) == count_before


def test_cli_parser_registers_pronunciation_and_harmony_atoms():
    import bdf_studio.cli as cli

    parser = cli.build_parser()
    harmony = parser.parse_args(["harmony", "project1", "track1", "third_up", "--delay-ticks", "12", "--volume", "0.5"])
    assert harmony.func is cli.cmd_harmony
    candidates = parser.parse_args(["pronunciation-candidates", "行", "zh"])
    assert candidates.func is cli.cmd_pronunciation_candidates
    applied = parser.parse_args(["apply-pronunciation", "project1", "track1", "note1", "hang2"])
    assert applied.func is cli.cmd_apply_pronunciation
    reset = parser.parse_args(["reset-pronunciation", "project1", "track1", "note1"])
    assert reset.func is cli.cmd_reset_pronunciation


def test_api_pronunciation_and_harmony_round_trip(tmp_path, monkeypatch):
    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp
    import bdf_studio.server.app as app_module

    store = ProjectStore(tmp_path / "projects")
    project = store.create("agent harmony")
    track = project.tracks[0]
    track.language = "zh"
    note = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="行"))
    store.save(project)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(mcp, "store", store)

    with TestClient(app_module.app) as client:
        response = client.get("/api/pronunciation-candidates", params={"lyric": "行", "language": "zh"})
        assert response.status_code == 200
        assert response.json()["candidates"][1]["syllable"] == "hang2"
        bad = client.get("/api/pronunciation-candidates", params={"lyric": "行走", "language": "zh"})
        assert bad.status_code == 422

        applied = client.post(f"/api/projects/{project.id}/tracks/{track.id}/notes/{note.id}/pronunciation", json={"syllable": "hang2"})
        assert applied.status_code == 200, applied.text
        assert applied.json()["note"]["symbols"] == ["zh_hang2"]
        assert store.get(project.id).track(track.id).note(note.id).phonemes[0].symbol == "zh_hang2"

        invalid = client.post(f"/api/projects/{project.id}/tracks/{track.id}/notes/{note.id}/pronunciation", json={"syllable": "la"})
        assert invalid.status_code == 422
        reset = client.delete(f"/api/projects/{project.id}/tracks/{track.id}/notes/{note.id}/pronunciation")
        assert reset.status_code == 200
        # Server-side invariant validation materializes the automatic reading after reset;
        # those symbols compare equal to automatic generation, so the override is cleared.
        assert reset.json()["note"]["symbols"] == ["ɕ", "iŋ"]

        modes = client.get("/api/harmony-modes")
        assert modes.status_code == 200
        assert "third_up" in modes.json()["supported"]
        harmony_response = client.post(f"/api/projects/{project.id}/tracks/{track.id}/harmony", json={"mode": "fifth_up", "delay_ticks": 24, "volume": 0.55, "scale_root": 0, "scale_type": "major"})
        assert harmony_response.status_code == 200, harmony_response.text
        harmony_payload = harmony_response.json()["tracks"][0]
        assert harmony_payload["volume"] == pytest.approx(0.55)
        assert harmony_payload["notes"][0]["pitch"] == 67
        assert harmony_payload["notes"][0]["start_ticks"] == 24

    cli.cmd_apply_pronunciation(SimpleNamespace(project=project.id, track=track.id, note=note.id, syllable="xing4"))
    assert store.get(project.id).track(track.id).note(note.id).phonemes[0].symbol == "zh_xing4"
    cli.cmd_reset_pronunciation(SimpleNamespace(project=project.id, track=track.id, note=note.id))
    assert store.get(project.id).track(track.id).note(note.id).phonemes == []

    cli.cmd_harmony(SimpleNamespace(project=project.id, track=track.id, mode="third_down", delay_ticks=0, volume=0.6, scale_root=0, scale_type="major", name=None))
    assert any(item.name == "Lead Vocal -3rd" for item in store.get(project.id).tracks)

    mcp_candidates = json.loads(mcp.list_pronunciation_candidates("行", "zh"))
    assert mcp_candidates["candidates"][0]["syllable"] == "xing2"
    mcp_apply = json.loads(mcp.apply_note_pronunciation(project.id, track.id, note.id, "hang2"))
    assert mcp_apply["symbols"] == ["zh_hang2"]
    mcp_reset = json.loads(mcp.reset_note_pronunciation(project.id, track.id, note.id))
    assert mcp_reset["symbols"] == []
    mcp_harmony = json.loads(mcp.create_harmony(project.id, track.id, "octave_up", volume=0.5))
    assert mcp_harmony["tracks"][0]["volume"] == pytest.approx(0.5)
    assert mcp_harmony["tracks"][0]["notes"][0]["pitch"] == 72
