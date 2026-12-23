"""Regression tests for Wave 42 independent code review backend/core/engine/importer/Tauri fixes."""
from __future__ import annotations

import io
import json
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import mido
import numpy as np
import pytest
import soundfile as sf
from fastapi import HTTPException
from fastapi.testclient import TestClient

from bdf_studio import cli
from bdf_studio.core import editing, handoff, partial_clips
from bdf_studio.core.audio import cleanup_superseded_generated_wav, downmix_to_stereo, mix_tracks
from bdf_studio.core.audio_editing import process_audio_clip
from bdf_studio.core.bounce import bounce_track_in_place
from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.freeze_ops import freeze_track, unfreeze_track
from bdf_studio.core.models import (
    AudioClip,
    ChordClip,
    ChordEvent,
    EffectInstance,
    EnvelopePoint,
    ExternalPluginSettings,
    Note,
    Project,
    Track,
    TrackType,
    VideoClip,
    VocalClip,
    ensure_track_vocal_clip_integrity,
)
from bdf_studio.core.unison import apply_unison_preset, configure_unison
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.core.voice_operations import delete_voice_with_project_cleanup
from bdf_studio.engines import acestep_worker, diffsinger, plugins, soulx
from bdf_studio.engines.vram import VRAMBusyError, VRAMManager
from bdf_studio.importers.midi import import_midi
from bdf_studio.importers.musicxml import import_musicxml
from bdf_studio.server import app as app_mod
from bdf_studio.server.render_service import RenderService


def test_w42_server_sec_01_host_rebinding_and_origin_and_ustx_allowlist(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(app_mod, "is_remote_mode", lambda: False)
    client = TestClient(app_mod.app)

    # DNS-rebinding Host header must be rejected with 403 on protected routes in loopback mode.
    r_host = client.get("/api/projects", headers={"Host": "evil.example.com:8765"})
    assert r_host.status_code == 403
    assert "Host" in r_host.text

    # Non-loopback Origin matching forged Host must also be rejected in loopback mode.
    r_orig = client.get(
        "/api/projects",
        headers={"Host": "127.0.0.1:8765", "Origin": "http://evil.example.com:8765"},
    )
    assert r_orig.status_code == 403

    # USTX package extraction must reject executable/plugin payloads.
    bad_zip = tmp_path / "bad_ustx.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("song.ustx", "name: demo\n")
        zf.writestr("payload.dll", b"MZ-fake")
    with pytest.raises(HTTPException) as exc_info:
        app_mod._extract_ustx_package_source(bad_zip, tmp_path / "extract")
    assert exc_info.value.status_code == 422
    assert "unsupported file type" in str(exc_info.value.detail)


def test_w42_eng_d_02_diffsinger_archive_allowlist_and_remote_plugin_defense(tmp_path: Path, monkeypatch):
    lib = DiffSingerLibrary(data_dir=tmp_path)
    bad_archive = tmp_path / "evil_vb.zip"
    with zipfile.ZipFile(bad_archive, "w") as zf:
        zf.writestr("vb/dsconfig.yaml", "phonemes: phonemes.txt\n")
        zf.writestr("vb/plugin.vst3/Contents/x86_64-win/evil.vst3", b"fake")
    with pytest.raises(ValueError, match="unsupported|plugin"):
        lib.import_archive_bytes("evil_vb.zip", bad_archive.read_bytes())

    # Remote plugin execution blocked inside process_external_plugin_effect even if persisted.
    monkeypatch.delenv("BDF_STUDIO_ALLOW_REMOTE_PLUGINS", raising=False)
    monkeypatch.setattr(plugins, "_REMOTE_MODE_PROVIDER", lambda: True)
    fx = EffectInstance(
        type="external_plugin",
        external_plugin=ExternalPluginSettings(
            id="p1",
            name="FakeFX",
            path=str(tmp_path / "fake.vst3"),
            format="vst3",
            kind="effect",
        ),
    )
    with pytest.raises(plugins.PluginHostError, match="remote mode"):
        plugins.process_external_plugin_effect(fx, np.zeros((128, 2), dtype=np.float32), 48000)


def test_w42_gap_sec_01_handoff_video_extension_allowlist_and_remote_media_path(tmp_path: Path, monkeypatch):
    secret = tmp_path / "secret.txt"
    secret.write_text("top-secret", encoding="utf-8")
    p_handoff = Project(title="Handoff Vid")
    p_handoff.video_track.clip = VideoClip(path=str(secret), start_ticks=0, duration_ticks=480)
    with pytest.raises(ValueError, match="supported video file"):
        handoff._prepare_video_clip(p_handoff, p_handoff.video_track.clip.id, tmp_path / "handoff_root")

    monkeypatch.setattr(app_mod, "is_remote_mode", lambda: True)
    assert not app_mod._is_allowed_workspace_media_path("/etc/passwd")


def test_w42_gap_eng_a_01_02_03_render_service_guards(tmp_path: Path):
    store_root = tmp_path / "projects"
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(store_root)
    proj = Project(title="W42 RenderService")
    track = proj.add_track(Track(name="Lead", type=TrackType.VOCAL, vocal_engine="diffsinger"))
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
    store.save(proj)

    svc = RenderService(store=store, render_root=tmp_path / "renders")

    # GAP-ENG-A-02: custom zero-shot voice_id falls back to track_vb_id instead of KeyError.
    from bdf_studio.core.models import UnisonVoice

    track.diffsinger_voicebank_id = "vb_track_main"
    assert svc._resolve_diffsinger_unison_voicebank(track, UnisonVoice(voice_id="voice_custom_123")) == "vb_track_main"

    # GAP-ENG-A-03: stale cached predicted_f0 with mismatched hash must NOT be spliced into fresh range prediction.
    pred_dir = tmp_path / "renders" / proj.id
    pred_dir.mkdir(parents=True, exist_ok=True)
    stale_payload = {
        "track_id": track.id,
        "vocal_input_hash": "stale_hash_value",
        "times": [0.1, 2.5],
        "f0_hz": [261.6, 330.0],
        "pitch_midi": [60.0, 64.0],
        "phoneme_timings": [],
        "voicebank_id": "vb1",
        "steps": 8,
    }
    (pred_dir / f"predicted_f0_{track.id}.json").write_text(json.dumps(stale_payload), encoding="utf-8")

    def fake_predict(*_args, **_kwargs):
        return {
            "times": [0.1, 0.2],
            "f0_hz": [261.6, 261.6],
            "pitch_midi": [60.0, 60.0],
            "phoneme_timings": [],
            "voicebank_id": "vb1",
            "steps": 8,
        }

    svc.diffsinger_engine.predict_pitch_and_duration = fake_predict  # type: ignore[method-assign]
    out = svc.predict_vocal_ai_pitch(proj.id, track.id, start_ticks=0, end_ticks=480)
    # 2.5s frame from stale cache must NOT survive into the fresh prediction.
    assert max(out["times"]) <= 0.25


def test_w42_cli_01_read_only_commands_skip_project_mutation_lock():
    assert not cli._cli_command_requires_project_lock(SimpleNamespace(func=cli.cmd_get_project))
    assert not cli._cli_command_requires_project_lock(SimpleNamespace(func=cli.cmd_export))
    assert not cli._cli_command_requires_project_lock(
        SimpleNamespace(func=cli.cmd_diffsinger, diffsinger_action="predict-pitch")
    )
    assert cli._cli_command_requires_project_lock(
        SimpleNamespace(func=cli.cmd_diffsinger, diffsinger_action="bake-pitch")
    )
    assert cli._cli_command_requires_project_lock(SimpleNamespace(func=cli.cmd_add_note))


def test_w42_core_a_02_and_diff_gap_core_02_03_ripple_delete():
    # CORE-A-02: intact chord loop cycles survive ripple delete with loop_count preserved.
    proj = Project(title="Chord Loops", ppq=480)
    proj.tracks.append(Track(name="Audio", type=TrackType.AUDIO))
    proj.chord_track.clips = [
        ChordClip(
            id="cc1",
            start_ticks=0,
            duration_ticks=960,
            loop_count=3,  # 4 cycles: [0,960), [960,1920), [1920,2880), [2880,3840)
            chords=[
                ChordEvent(id="ch_c", start_ticks=0, duration_ticks=480, root=0),
                ChordEvent(id="ch_am", start_ticks=480, duration_ticks=480, root=9),
            ],
        )
    ]
    # Deleting whole cycle 1 [960, 1920) collapses cleanly into 3 intact cycles (loop_count=2).
    editing.ripple_delete_time_range(proj, 960, 1920)
    assert len(proj.chord_track.clips) == 1
    assert proj.chord_track.clips[0].loop_count == 2
    assert proj.chord_track.clips[0].duration_ticks == 960

    # DIFF-GAP-CORE-03: ripple delete splitting vocal clip must NOT inject out-of-span absolute_pitch anchors.
    proj_pitch = Project(title="Abs Pitch Split", ppq=480)
    vtrack = proj_pitch.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vc = VocalClip(start_ticks=0, duration_ticks=9600)
    vc.automation.pitch_cents = [
        EnvelopePoint(ticks=6000, value=0.0, absolute_pitch=64.0),
        EnvelopePoint(ticks=8000, value=0.0, absolute_pitch=67.0),
    ]
    vtrack.vocal_clips.append(vc)
    editing.ripple_delete_time_range(proj_pitch, 2000, 4000)
    vtrack_after = proj_pitch.tracks[0]
    assert len(vtrack_after.vocal_clips) == 2
    left_vc, right_vc = vtrack_after.vocal_clips
    assert left_vc.automation.pitch_cents == []
    assert [pt.ticks for pt in right_vc.automation.pitch_cents] == [4000, 6000]
    assert all(pt.absolute_pitch is not None for pt in right_vc.automation.pitch_cents)

    # DIFF-GAP-CORE-02: mid-video ripple delete fails loudly with zero mutation.
    proj_vid = Project(title="Video Mid", ppq=480)
    proj_vid.tracks.append(Track(name="Audio", type=TrackType.AUDIO))
    proj_vid.video_track.clip = VideoClip(path="/tmp/x.mp4", start_ticks=0, duration_ticks=9600)
    with pytest.raises(ValueError, match="video clip"):
        editing.ripple_delete_time_range(proj_vid, 2000, 4000)
    assert proj_vid.video_track.clip.duration_ticks == 9600


def test_w42_core_gap_02_mixed_absolute_relative_pitch_split():
    pts = [
        EnvelopePoint(ticks=100, value=50.0, absolute_pitch=None),
        EnvelopePoint(ticks=200, value=0.0, absolute_pitch=64.0),
    ]
    boundary = partial_clips._automation_boundary_point(pts, 160)
    assert boundary is not None
    assert boundary.ticks == 160
    assert boundary.absolute_pitch is None


def test_w42_core_b_02_multichannel_downmix_preserves_channels_3_to_n():
    # 6-channel buffer with energy ONLY in channel 4 (surround left, index 4)
    buf = np.zeros((256, 6), dtype=np.float32)
    buf[:, 4] = 0.8
    stereo = downmix_to_stereo(buf)
    assert stereo.shape == (256, 2)
    assert float(np.max(np.abs(stereo[:, 0]))) > 0.2

    mixed = mix_tracks([(buf, 48000)], sample_rate=48000, prevent_clipping=False)
    assert float(np.max(np.abs(mixed[:, 0]))) > 0.2


def test_w42_core_b_03_superseded_generated_wav_cleanup(tmp_path: Path):
    sr = 48000
    t = np.arange(sr // 4, dtype=np.float32) / sr
    src = tmp_path / "user_source.wav"
    sf.write(src, (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), sr)

    proj = Project(title="Cleanup", bpm=120)
    track = proj.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(src), start_ticks=0, duration_ticks=480)
    track.clips.append(clip)

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    _, first_out, _ = process_audio_clip(proj, clip, "normalize", uploads)
    assert first_out.exists()
    assert src.exists()  # Original user upload must NEVER be deleted

    _, second_out, _ = process_audio_clip(proj, clip, "reverse", uploads)
    assert second_out.exists()
    assert not first_out.exists()  # Superseded clipproc_* proxy is cleaned up
    assert src.exists()

    # Freeze + unfreeze on MIDI track cleans up freeze-*.wav
    from bdf_studio.core.models import MidiClip, MidiNote

    mtrack = proj.add_track(Track(name="Keys", type=TrackType.MIDI))
    mtrack.midi_clips.append(
        MidiClip(start_ticks=0, duration_ticks=480, notes=[MidiNote(start_ticks=0, duration_ticks=240, pitch=60, velocity=100)])
    )
    _, _, freeze_wav = freeze_track(proj, mtrack.id, uploads)
    assert freeze_wav.exists()
    unfreeze_track(proj, mtrack.id)
    assert not freeze_wav.exists()

    # Safety: cleanup helper refuses to delete non-generated user filenames
    assert not cleanup_superseded_generated_wav(proj, str(src), managed_dir=tmp_path)
    assert src.exists()


def test_w42_core_b_05_selected_clip_bounce_preserves_remaining_vocal_audio(tmp_path: Path):
    from bdf_studio.core.render_fingerprint import vocal_render_input_hash

    sr = 48000
    t = np.arange(sr * 2, dtype=np.float32) / sr
    wav = tmp_path / "vocal.wav"
    sf.write(wav, (0.25 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)

    proj = Project(title="Two Vocal Clips", bpm=120)
    track = proj.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vc1 = VocalClip(start_ticks=0, duration_ticks=960)
    vc2 = VocalClip(start_ticks=960, duration_ticks=960)
    track.vocal_clips = [vc1, vc2]
    track.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la", clip_id=vc1.id),
        Note(start_ticks=960, duration_ticks=480, pitch=64, lyric="ma", clip_id=vc2.id),
    ]
    track.render_path = str(wav)
    track.render_fingerprint = vocal_render_input_hash(proj, track)

    bounce_track_in_place(proj, track.id, tmp_path / "out", clip_id=vc1.id, destination="replace")
    # Whole-track render_path is cleared, while remaining clip vc2 receives a fresh clip-local render!
    assert track.render_path is None
    assert track.vocal_render_mode == "clip_local"
    assert vc2.render_path is not None and Path(vc2.render_path).exists()
    vc2_audio, _ = sf.read(vc2.render_path, always_2d=True)
    assert float(np.max(np.abs(vc2_audio))) > 0.1


def test_w42_core_c_02_unison_preset_validates_deleted_voices(tmp_path: Path):
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    vlib = VoiceLibrary(tmp_path / "voices")
    ref = tmp_path / "singer.wav"
    sf.write(ref, np.zeros(4800, dtype=np.float32), 48000)
    with ref.open("rb") as fh:
        voice = vlib.create("TempSinger.wav", fh)

    proj = Project(title="Unison Check")
    track = proj.add_track(Track(name="Lead", type=TrackType.VOCAL, voice_id=voice.id, reference_voice_path=voice.path))
    configure_unison(proj, track.id, enabled=True, offset_ms=12.0, spread=0.5)
    preset = vlib.save_unison_preset(
        "MyStack", ["lead"], "zh", 12.0, 0.5, [{"voice_id": voice.id, "reference_voice_path": voice.path, "gain": 1.0}]
    )

    # Deleting a voice referenced by a saved unison preset is rejected without unassign=True.
    with pytest.raises(RuntimeError, match="unison preset"):
        delete_voice_with_project_cleanup(store, vlib, voice.id, unassign=False)

    # Applying a preset whose voice no longer exists in voice_library (or on disk) fails loudly.
    stale_preset = preset.model_copy(
        update={"voices": [preset.voices[0].model_copy(update={"voice_id": "voice_deleted_999", "reference_voice_path": str(tmp_path / "gone.wav")})]}
    )
    second = proj.add_track(Track(name="Lead 2", type=TrackType.VOCAL))
    with pytest.raises(ValueError, match="missing or deleted voice"):
        apply_unison_preset(proj, second.id, stale_preset, voice_library=vlib)

    # unassign=True cleans up the preset referencing the deleted voice.
    res = delete_voice_with_project_cleanup(store, vlib, voice.id, unassign=True)
    assert res["presets_cleaned"] == 1
    assert vlib.list_unison_presets() == []


def test_w42_x_data_02_note_update_cannot_expand_into_neighbor_vocal_clip():
    proj = Project(title="Clip Containment", ppq=480)
    track = proj.add_track(Track(name="Lead", type=TrackType.VOCAL))
    clip_a = VocalClip(id="vc_a", start_ticks=0, duration_ticks=960)
    clip_b = VocalClip(id="vc_b", start_ticks=960, duration_ticks=1920)
    track.vocal_clips = [clip_a, clip_b]
    note_a = Note(id="n_a", start_ticks=480, duration_ticks=480, pitch=60, lyric="la", clip_id=clip_a.id)
    note_b = Note(id="n_b", start_ticks=2400, duration_ticks=480, pitch=62, lyric="ma", clip_id=clip_b.id)
    track.notes = [note_a, note_b]

    with pytest.raises(ValueError, match="adjacent vocal clip"):
        editing.update_note(proj, track.id, note_a.id, {"duration_ticks": 1520})

    # Even if mutated directly, ensure_track_vocal_clip_integrity refuses to silently create overlap.
    note_a.duration_ticks = 1520
    with pytest.raises(ValueError, match="adjacent vocal clip"):
        ensure_track_vocal_clip_integrity(track, proj.ppq)


def test_w42_eng_a_01_unified_word_div_includes_sp_gaps():
    Seg = diffsinger._PaddedSegment
    segs = [
        Seg("SP", 100.0, 10, 0.0, 100.0, -1, 0, 0, False, False, True, ""),
        Seg("m", 50.0, 5, 100.0, 150.0, 0, 60, 0, False, False, False, "n1"),
        Seg("a", 200.0, 20, 150.0, 350.0, 0, 60, 0, True, False, False, "n1"),
        Seg("SP", 150.0, 15, 350.0, 500.0, -1, 0, 0, False, False, True, ""),
        Seg("a", 200.0, 20, 500.0, 700.0, 1, 62, 0, True, False, False, "n2"),
        Seg("SP", 100.0, 10, 700.0, 800.0, -1, 0, 0, False, False, True, ""),
    ]
    ph_dur = [s.duration_frames for s in segs]
    word_div, word_dur = diffsinger._build_word_div_and_dur(segs, ph_dur)
    # SP gap at index 3 must start its own word boundary (same as dur predictor).
    assert int(word_div.sum()) == len(segs)
    assert word_div.tolist() == [[2, 1, 1, 1, 1]]
    assert int(word_dur.sum()) == sum(ph_dur)


def test_w42_x_race_01_vram_acquire_timeout_raises_busy():
    vm = VRAMManager(budget_gb=12.0)
    entered = threading.Event()
    release = threading.Event()

    def holder():
        with vm.acquire("soulx", 2.0):
            entered.set()
            release.wait(timeout=5.0)

    t = threading.Thread(target=holder)
    t.start()
    try:
        assert entered.wait(timeout=2.0)
        t0 = time.monotonic()
        with pytest.raises(VRAMBusyError):
            with vm.acquire("diffsinger", 1.5, timeout_s=0.15):
                pass
        assert time.monotonic() - t0 < 1.5
    finally:
        release.set()
        t.join(timeout=2.0)


def test_w42_gap_eng_b_01_and_02_soulx_preonset_preserves_short_and_multitoken_predecessors(tmp_path: Path):
    phoneset_path = tmp_path / "phoneset.json"
    phoneset_path.write_text(
        json.dumps(["<SP>", "zh_a5", "zh_a1", "zh_ma5", "zh_ma1", "zh_ba5", "zh_ba1"]),
        encoding="utf-8",
    )

    # GAP-ENG-B-01: short 62.5ms note "啊" at 500ms followed immediately by consonant-onset "吗"
    proj1 = Project(title="Short Pred", ppq=480, bpm=120.0)
    t1 = proj1.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    t1.notes = [
        Note(start_ticks=480, duration_ticks=60, pitch=60, lyric="啊"),
        Note(start_ticks=540, duration_ticks=480, pitch=62, lyric="吗"),
    ]
    rows1 = soulx.build_soulx_target_metadata(proj1, t1, phoneset_path)
    durs1 = [float(x) for x in rows1[0]["duration"].split()]
    texts1 = rows1[0]["text"].split()
    # Leading spacer before "啊" must stay >= 0.500 + preroll (ZERO early shift of "啊"!).
    assert texts1[0] == "<SP>"
    assert durs1[0] == pytest.approx(0.5 + soulx.SCORE_PREROLL_S, abs=0.002)
    # "啊" itself must not be crushed down to the 20ms floor (kept >= 50% of 62.5ms = 31.25ms).
    assert durs1[1] >= 0.030

    # GAP-ENG-B-02: multi-token predecessor note (2 syllables on 125ms note = 62.5ms/token) followed by "吗"
    proj2 = Project(title="Multi Token Pred", ppq=480, bpm=120.0)
    t2 = proj2.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    t2.notes = [
        Note(start_ticks=480, duration_ticks=120, pitch=60, lyric="啊吧"),
        Note(start_ticks=600, duration_ticks=480, pitch=62, lyric="吗"),
    ]
    # Must succeed without PhonemeError and without shifting the leading spacer!
    rows2 = soulx.build_soulx_target_metadata(proj2, t2, phoneset_path)
    durs2 = [float(x) for x in rows2[0]["duration"].split()]
    assert durs2[0] == pytest.approx(0.5 + soulx.SCORE_PREROLL_S, abs=0.002)


def test_w42_fmt_b_01_musicxml_pickup_aligns_signature_map(tmp_path: Path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="3.1">
  <part-list><score-part id="P1"><part-name>Vocal</part-name></score-part></part-list>
  <part id="P1">
    <measure number="0" implicit="yes">
      <attributes>
        <divisions>1</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
      </attributes>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>1</duration><lyric><text>la</text></lyric></note>
    </measure>
    <measure number="1">
      <attributes>
        <time><beats>3</beats><beat-type>4</beat-type></time>
      </attributes>
      <note><pitch><step>D</step><octave>4</octave></pitch><duration>3</duration><lyric><text>ma</text></lyric></note>
    </measure>
  </part>
</score-partwise>
"""
    p = tmp_path / "pickup.musicxml"
    p.write_text(xml, encoding="utf-8")
    proj = import_musicxml(p)
    notes = proj.tracks[0].notes
    # Measure 0 (1-beat pickup in 4/4) is right-aligned to bar 0 beat 4 (ticks 1440..1920),
    # and Measure 1 (3/4) lands on exact bar 1 (tick 1920), matching signature_map!
    assert notes[0].start_ticks == 1440
    assert notes[1].start_ticks == 1920
    assert proj.ticks_for_bar(1) == 1920
    sig = proj.signature_at_tick(notes[1].start_ticks)
    assert (sig.numerator, sig.denominator) == (3, 4)


def test_w42_fmt_b_03_04_and_pre_existing_01_midi_hardening(tmp_path: Path, monkeypatch):
    # FMT-B-04: GBK-encoded Chinese lyrics & track name import cleanly instead of UnicodeDecodeError.
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    gbk_name = "中文轨道".encode("gb18030").decode("latin-1")
    gbk_lyric = "你好".encode("gb18030").decode("latin-1")
    with mido.midifiles.meta.meta_charset("latin-1"):
        tr.append(mido.MetaMessage("track_name", name=gbk_name, time=0))
        tr.append(mido.MetaMessage("lyrics", text=gbk_lyric, time=0))
        tr.append(mido.Message("note_on", note=60, velocity=90, time=0))
        tr.append(mido.Message("note_off", note=60, velocity=0, time=480))
        gbk_path = tmp_path / "gbk.mid"
        mid.save(str(gbk_path))
    imported = import_midi(gbk_path)
    assert imported.tracks[0].name == "中文轨道"
    assert imported.tracks[0].notes[0].lyric == "你好"

    # FMT-B-03: note cap rejects oversized note-dense MIDI cleanly.
    import bdf_studio.importers.midi as midi_mod

    monkeypatch.setattr(midi_mod, "MAX_MIDI_NOTES", 1)
    mid2 = mido.MidiFile(ticks_per_beat=480)
    tr2 = mido.MidiTrack()
    mid2.tracks.append(tr2)
    for pitch in (60, 62):
        tr2.append(mido.Message("note_on", note=pitch, velocity=90, time=0))
        tr2.append(mido.Message("note_off", note=pitch, velocity=0, time=240))
    dense_path = tmp_path / "dense.mid"
    mid2.save(str(dense_path))
    with pytest.raises(ValueError, match="maximum supported note count"):
        import_midi(dense_path)

    # PRE-EXISTING-01: SMPTE negative ticks_per_beat rejected cleanly & Project.ppq >= 1 enforced.
    smpte_buf = io.BytesIO()
    mido.MidiFile(ticks_per_beat=480).save(file=smpte_buf)
    raw = bytearray(smpte_buf.getvalue())
    # Patch division bytes (offset 12..14 in standard MThd header) to 0xE728 (-25 fps, 40 tpf).
    raw[12] = 0xE7
    raw[13] = 0x28
    smpte_path = tmp_path / "smpte.mid"
    smpte_path.write_bytes(bytes(raw))
    with pytest.raises(ValueError, match="SMPTE"):
        import_midi(smpte_path)
    with pytest.raises(ValueError):
        Project(title="Bad PPQ", ppq=-480)


def test_w42_eng_c_01_acestep_fp32_fallback_reinitializes_with_offload_and_avoids_sticky_oom(tmp_path: Path, monkeypatch):
    # Verify fallback_offload_keys + clean cache recovery on FP32 fallback without touching CUDA.
    calls: list[dict] = []
    good_wav = tmp_path / "good.wav"
    t = np.arange(4800, dtype=np.float32) / 48000.0
    sf.write(good_wav, (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), 48000)

    def fake_ensure(cfg, cache):
        calls.append(dict(cfg))
        offload = bool(cfg.get("offload_to_cpu", True)) and bool(cfg.get("offload_dit_to_cpu", True))
        prec = "fp32" if cfg.get("precision") == "fp32" else "bf16"
        forced = "float32" if prec == "fp32" else "bfloat16"

        def fake_gen(_h, _llm, _p, _g, save_dir=""):
            if prec == "bf16":
                return SimpleNamespace(success=False, error="CUDA NaN overflow", audios=[])
            return SimpleNamespace(success=True, error="", audios=[{"path": str(good_wav)}])

        return (
            SimpleNamespace(),
            {},
            lambda **kw: kw,
            lambda **kw: kw,
            fake_gen,
            False,
            "acestep-v15-turbo",
            1.0,
            forced,
            prec,
            "full_offload" if offload else "gpu_resident",
            ("acestep-v15-turbo", "cuda", offload, offload, prec, False),
            ("acestep-v15-turbo", "cuda", "bf16"),
        )

    monkeypatch.setattr(acestep_worker, "_ensure_real_handler", fake_ensure)
    monkeypatch.setattr(acestep_worker, "build_generation_params", lambda cfg, cls, instr: {})
    monkeypatch.setattr(acestep_worker, "build_generation_config", lambda cfg, cls: {})

    cache: dict = {}
    res = acestep_worker._run_real_generate(
        {"config": {"save_dir": str(tmp_path), "offload_to_cpu": False, "offload_dit_to_cpu": False}},
        cache,
    )
    assert res["ok"] is True
    assert res["precision"] == "fp32"
    assert res["offload_mode"] == "full_offload"
    assert len(calls) == 2
    assert calls[1]["offload_to_cpu"] is True
    assert calls[1]["offload_dit_to_cpu"] is True


def test_w42_eng_d_01_isolated_plugin_worker_handles_timeout_and_crash(tmp_path: Path, monkeypatch):
    # Verify _process_external_plugin_isolated catches timeouts and crashes without killing host.
    fx = EffectInstance(
        type="external_plugin",
        external_plugin=ExternalPluginSettings(
            id="p_iso",
            name="CrashyVST",
            path=str(tmp_path / "crashy.vst3"),
            format="vst3",
            kind="effect",
        ),
    )

    def fake_timeout(*_args, **_kwargs):
        raise plugins.subprocess.TimeoutExpired(cmd=["python"], timeout=1.0)

    monkeypatch.setattr(plugins, "_run_inspection_worker", fake_timeout)
    with pytest.raises(plugins.PluginHostError, match="timed out"):
        plugins._process_external_plugin_isolated(fx, np.zeros((128, 2), dtype=np.float32), 48000, timeout=1.0)

    def fake_crash(*_args, **_kwargs):
        return plugins.subprocess.CompletedProcess(["python"], -11, "", "SIGSEGV")

    monkeypatch.setattr(plugins, "_run_inspection_worker", fake_crash)
    with pytest.raises(plugins.PluginHostError, match="crashed"):
        plugins._process_external_plugin_isolated(fx, np.zeros((128, 2), dtype=np.float32), 48000, timeout=1.0)
