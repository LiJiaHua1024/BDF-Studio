from __future__ import annotations

import json
import math
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

import bdf_studio.core.audio_editing as audio_editing_module
import bdf_studio.core.video as video_module
import bdf_studio.exporters.master as master_module
import bdf_studio.exporters.video as video_exporter_module
from bdf_studio.core.audio import dbfs, normalize_loudness, read_audio, true_peak_db
from bdf_studio.core.audio_editing import (
    process_audio_clip,
    set_clip_start_at_warp_position,
    set_clip_warp_enabled,
    slide_clip_warp,
    sync_clip_warp_to_project,
    update_clip_warp_markers,
)
from bdf_studio.core.effects import apply_effect_chain
from bdf_studio.core.enhance_replace import (
    apply_enhancement_replacement,
    snapshot_contributing_sources,
    validate_replacement_snapshot,
)
from bdf_studio.core.models import (
    AudioClip,
    Breath,
    EffectInstance,
    EQ3Settings,
    LimiterSettings,
    MidiClip,
    MidiNote,
    Note,
    Project,
    Track,
    TrackType,
    VideoClip,
    VocalClip,
    WarpMarker,
)
from bdf_studio.core.speech import (
    MAX_SPEECH_ROW_CHARACTERS,
    parse_speech_script,
    storyboard_rows_from_script,
    synthesize_speech_line_preview,
    validate_storyboard_rows,
)
from bdf_studio.core.speech_storyboard import save_speech_storyboard_rows
from bdf_studio.core.video import (
    configure_video_track,
    detach_video_audio,
    import_video_clip,
    probe_video,
    reattach_video_audio,
    replace_video_clip,
)
from bdf_studio.exporters.master import (
    _bounded_int,
    audible_tracks,
    build_karaoke_ass,
    embedded_video_audio_audible,
    export_lyrics_video,
    export_master_wav,
    export_stems_zip,
    write_standards_compliant_master,
)
from bdf_studio.exporters.video import (
    VideoExportSettings,
    export_project_video,
    probe_video_export_source,
)


def _write_wav(path: Path, samples: np.ndarray, sr: int = 24000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.asarray(samples, dtype=np.float32), sr, subtype="PCM_24")
    return path


def _mock_rubberband(monkeypatch) -> None:
    """Replace ffmpeg Rubber Band with deterministic in-process scipy resampling."""
    from scipy.signal import resample

    def fake_rb(segment: np.ndarray, sample_rate: int, *, tempo: float = 1.0, pitch: float = 1.0, transients: str = "crisp") -> np.ndarray:
        del pitch, transients
        target_len = max(1, int(round(len(segment) / tempo)))
        if target_len == len(segment):
            return np.asarray(segment, dtype=np.float32)
        out = resample(np.asarray(segment, dtype=np.float64), target_len, axis=0)
        return np.asarray(out, dtype=np.float32)

    monkeypatch.setattr(audio_editing_module, "_rubberband", fake_rb)


def test_true_peak_db_4x_oversampling_catches_intersample_peaks():
    sr = 48000
    t = np.arange(sr // 5, dtype=np.float64) / sr
    # Quarter-sample-rate sine at pi/4 phase: sample values are +-0.9*sqrt(2)/2 (~-3.93 dBFS),
    # while true continuous-time peak is 0.90 (~-0.915 dBTP > -1.0 dBTP).
    isp = (0.90 * np.sin(2.0 * np.pi * (sr / 4.0) * t + np.pi / 4.0)).astype(np.float32)
    assert dbfs(isp) < -3.5
    tp = true_peak_db(isp, sr)
    assert tp > -1.0

    normalized = normalize_loudness(np.column_stack([isp, isp]), sr, target_lufs=-6.0)
    assert true_peak_db(normalized, sr) <= -1.0

    # Short 1-sample and >chunk boundary coverage.
    assert true_peak_db(np.array([0.5], dtype=np.float32), sr) == pytest.approx(20.0 * math.log10(0.5), abs=0.2)
    long_buf = np.zeros((510_000, 1), dtype=np.float32)
    long_buf[500_005 : 500_205, 0] = isp[:200]
    assert true_peak_db(long_buf, sr) > -1.0


def test_little_limiter_enforces_oversampled_true_peak_ceiling():
    sr = 48000
    t = np.arange(sr // 5, dtype=np.float64) / sr
    # Sample peak is 0.672 (-3.45 dBFS), inter-sample true peak is 0.95 (-0.45 dBTP).
    isp = (0.95 * np.sin(2.0 * np.pi * (sr / 4.0) * t + np.pi / 4.0)).astype(np.float32)[:, None]
    effect = EffectInstance(
        type="little_limiter",
        little_limiter=LimiterSettings(gain_db=0.0, ceiling_db=-1.0, attack_ms=1.0, release_ms=100.0),
    )
    limited = apply_effect_chain(isp, sr, [effect])
    assert true_peak_db(limited, sr) <= -1.0

    # Impulse lookahead ceiling remains strictly respected.
    impulse = np.zeros((sr // 4, 2), dtype=np.float32)
    impulse[2000] = 0.8
    effect_imp = EffectInstance(
        type="little_limiter",
        little_limiter=LimiterSettings(gain_db=12.0, ceiling_db=-6.0, attack_ms=5.0, release_ms=120.0),
    )
    limited_imp = apply_effect_chain(impulse, sr, [effect_imp])
    assert true_peak_db(limited_imp, sr) <= -6.0 + 1e-4


def test_bake_while_warp_disabled_updates_snapshot_and_prevents_revert(tmp_path, monkeypatch):
    _mock_rubberband(monkeypatch)
    sr = 24000
    t = np.arange(sr * 2) / sr
    quiet = (0.05 * np.sin(2.0 * np.pi * 220.0 * t))[:, None].repeat(2, axis=1)
    src = _write_wav(tmp_path / "src.wav", quiet, sr)
    project = Project(title="BakeWhileOff", bpm=120.0)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(src), start_ticks=0, duration_ticks=1920)
    track.clips.append(clip)
    uploads = tmp_path / "uploads"

    # Enable non-identity warp -> disable -> bake normalize -> re-enable warp.
    update_clip_warp_markers(
        project,
        clip,
        [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.0, target_seconds=1.3), WarpMarker(source_seconds=2.0, target_seconds=2.0)],
        uploads,
    )
    set_clip_warp_enabled(project, clip, False, uploads)
    normalized, _, _ = process_audio_clip(project, clip, "normalize", uploads)
    assert normalized.warp_source is not None
    assert normalized.warp_source["path"] == normalized.path

    reenabled, _ = set_clip_warp_enabled(project, normalized, True, uploads)
    rendered, _ = read_audio(Path(reenabled.path))
    assert float(np.max(np.abs(rendered))) > 0.5  # normalized (-3 dBFS), not reverted 0.05

    # Disable -> bake time_stretch (duration changes) -> re-enable warp cleanly.
    set_clip_warp_enabled(project, reenabled, False, uploads)
    stretched, _, _ = process_audio_clip(project, reenabled, "time_stretch", uploads, tempo_factor=0.5)
    assert stretched.warp_source is None
    assert stretched.warp_markers == []
    assert stretched.duration_ticks == 3840
    stretched_warped, _ = set_clip_warp_enabled(project, stretched, True, uploads)
    assert stretched_warped.warp_active is True
    assert stretched_warped.duration_ticks == 3840


def test_reverse_warped_clip_does_not_shrink_mirrored_implicit_end_marker(tmp_path, monkeypatch):
    _mock_rubberband(monkeypatch)
    sr = 24000
    samples = np.ones((sr * 2, 2), dtype=np.float32) * 0.2
    src = _write_wav(tmp_path / "rev.wav", samples, sr)
    project = Project(title="ReverseImplicit", bpm=120.0)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(src), start_ticks=0, duration_ticks=1920)
    track.clips.append(clip)
    uploads = tmp_path / "uploads"

    # Implicit end target: 1.5 + (2.0 - 1.0) = 2.5s.
    markers = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=1.0, target_seconds=1.5),
        WarpMarker(source_seconds=2.0, target_seconds=2.5),
    ]
    warped, _ = update_clip_warp_markers(project, clip, markers, uploads)
    reversed_clip, out_path, _ = process_audio_clip(project, warped, "reverse", uploads)
    assert out_path is not None
    assert [(m.source_seconds, m.target_seconds) for m in reversed_clip.warp_markers] == [
        (0.0, 0.0),
        (1.0, pytest.approx(1.0)),
        (2.0, pytest.approx(2.5)),
    ]
    assert reversed_clip.duration_ticks == 2400
    assert len(read_audio(out_path)[0]) == int(round(2.5 * sr))


def test_set_clip_start_at_warp_position_slide_and_left_crop(tmp_path, monkeypatch):
    _mock_rubberband(monkeypatch)
    sr = 24000
    uploads = tmp_path / "uploads"

    # 1. Non-zero slide must not be double-subtracted.
    samples = np.zeros((sr * 4, 2), dtype=np.float32)
    samples[int(1.2 * sr) : int(1.2 * sr) + 48] = 0.7
    src = _write_wav(tmp_path / "slide_start.wav", samples, sr)
    project = Project(title="SlideStart", bpm=120.0)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(src), start_ticks=0, duration_ticks=3840)
    track.clips.append(clip)
    update_clip_warp_markers(project, clip, [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=4.0, target_seconds=4.0)], uploads)
    slid, _ = slide_clip_warp(project, clip, 0.5, uploads)
    started, _ = set_clip_start_at_warp_position(project, slid, 1.0, uploads)
    assert started.warp_source is not None
    assert started.warp_source["source_offset_seconds"] == pytest.approx(0.5, abs=1e-5)
    assert started.warp_source["offset_ticks"] == 480

    # 2. Left-cropped warped clip resets output offset and sets new remaining duration.
    samples2 = np.zeros((sr * 4, 2), dtype=np.float32)
    samples2[int(2.5 * sr) : int(2.5 * sr) + 48] = 0.8
    src2 = _write_wav(tmp_path / "cropped_start.wav", samples2, sr)
    project2 = Project(title="CroppedStart", bpm=120.0)
    track2 = project2.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip2 = AudioClip(path=str(src2), start_ticks=960, duration_ticks=3840)
    track2.clips.append(clip2)
    warped2, _ = update_clip_warp_markers(
        project2,
        clip2,
        [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.0, target_seconds=1.5), WarpMarker(source_seconds=4.0, target_seconds=4.0)],
        uploads,
    )
    # Left crop by 1.0s (960 ticks).
    warped2.start_ticks += 960
    warped2.offset_ticks += 960
    warped2.duration_ticks = 2880

    rebased, out2 = set_clip_start_at_warp_position(project2, warped2, 2.0, uploads)
    assert rebased.start_ticks == 1920
    assert rebased.offset_ticks == 0
    assert rebased.duration_ticks == 1920  # remaining 2.0s [2.0..4.0]
    assert len(read_audio(out2)[0]) == sr * 2


def test_warp_slide_preserved_across_disable_and_reenable(tmp_path, monkeypatch):
    _mock_rubberband(monkeypatch)
    sr = 24000
    samples = np.zeros((sr * 3, 2), dtype=np.float32)
    center = int(1.0 * sr)
    samples[center : center + 48] = 0.8 * np.sin(2.0 * np.pi * 900.0 * np.arange(48) / sr)[:, None]
    src = _write_wav(tmp_path / "slide_toggle.wav", samples, sr)
    project = Project(title="SlideToggle", bpm=120.0)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(src), start_ticks=0, duration_ticks=1920)
    track.clips.append(clip)
    uploads = tmp_path / "uploads"

    set_clip_warp_enabled(project, clip, True, uploads)
    slid, _ = slide_clip_warp(project, clip, 0.5, uploads)
    disabled, _ = set_clip_warp_enabled(project, slid, False, uploads)
    assert disabled.warp_active is False

    # Re-enable with identity markers + non-zero slide must render slid proxy (not None).
    reenabled, out_path = set_clip_warp_enabled(project, disabled, True, uploads)
    assert reenabled.warp_active is True
    assert reenabled.warp_slide_seconds == pytest.approx(0.5)
    assert out_path is not None and out_path.exists()
    proxy_audio, _ = read_audio(out_path)
    peak_sec = int(np.argmax(np.abs(proxy_audio[:, 0]))) / sr
    assert peak_sec == pytest.approx(1.5, abs=0.01)


def test_consecutive_slides_on_non_identity_dual_marker_warp_and_active_tempo_preserve(tmp_path, monkeypatch):
    _mock_rubberband(monkeypatch)
    sr = 24000
    samples = np.ones((sr * 3, 2), dtype=np.float32) * 0.2
    src = _write_wav(tmp_path / "dual.wav", samples, sr)
    project = Project(title="DualSlideTempo", bpm=120.0)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(src), start_ticks=0, duration_ticks=1920)
    track.clips.append(clip)
    uploads = tmp_path / "uploads"

    # CAND-audio-core-08: consecutive slides on non-identity dual-marker warp must succeed.
    warped, _ = update_clip_warp_markers(
        project,
        clip,
        [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=2.0, target_seconds=2.5)],
        uploads,
    )
    slid1, _ = slide_clip_warp(project, warped, 0.4, uploads)
    assert len(slid1.warp_markers) == 2
    slid2, _ = slide_clip_warp(project, slid1, -0.3, uploads)
    assert len(slid2.warp_markers) == 2
    assert slid2.warp_slide_seconds == pytest.approx(-0.3)

    # CAND-audio-core-07: analyze_tempo while warp_active survives re-render, sync, and warp off.
    fake_librosa = SimpleNamespace(
        onset=SimpleNamespace(onset_strength=lambda y, sr: np.linspace(0.1, 1.0, 40)),
        beat=SimpleNamespace(beat_track=lambda onset_envelope, sr: (np.array([128.0]), np.array([4, 12, 20, 28]))),
        frames_to_time=lambda frames, sr: np.asarray(frames, dtype=np.float64) * 0.05,
    )
    monkeypatch.setitem(sys.modules, "librosa", fake_librosa)

    _, _, bpm = process_audio_clip(project, slid2, "analyze_tempo", uploads)
    assert bpm == pytest.approx(128.0)
    assert slid2.warp_source is not None and slid2.warp_source["analyzed_bpm"] == pytest.approx(128.0)
    assert len(slid2.beat_times) == 4 and len(slid2.downbeat_times) >= 1

    # Subsequent warp render must retain analyzed beats/downbeats.
    rerendered, _ = update_clip_warp_markers(
        project,
        slid2,
        [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.0, target_seconds=1.2), WarpMarker(source_seconds=2.0, target_seconds=2.5)],
        uploads,
    )
    assert rerendered.analyzed_bpm == pytest.approx(128.0)
    assert len(rerendered.beat_times) == 4
    assert len(rerendered.downbeat_times) >= 1

    # Sync to project uses persisted unwarped downbeats without raising.
    synced, _ = sync_clip_warp_to_project(project, rerendered, uploads)
    assert synced.warp_active is True

    # Disabling warp preserves analyzed_bpm, beat_times, downbeat_times.
    disabled, _ = set_clip_warp_enabled(project, synced, False, uploads)
    assert disabled.analyzed_bpm == pytest.approx(128.0)
    assert len(disabled.beat_times) == 4
    assert len(disabled.downbeat_times) >= 1


def test_enhance_replace_excludes_disabled_vocal_clips_handles_breaths_and_none_duration(tmp_path):
    sr = 24000
    wav_8s = _write_wav(tmp_path / "bed_8s.wav", np.ones((sr * 8, 2), dtype=np.float32) * 0.2, sr)
    project = Project(title="EnhanceReplace", bpm=120.0)

    inst = project.add_track(Track(name="Inst", type=TrackType.AUDIO))
    none_clip = AudioClip(path=str(wav_8s), start_ticks=0, duration_ticks=None)
    inst.clips.append(none_clip)

    vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="en"))
    active_vc = VocalClip(name="Active", start_ticks=0, duration_ticks=960, disabled=False)
    disabled_vc = VocalClip(name="Disabled", start_ticks=960, duration_ticks=480, disabled=True)
    vocal.vocal_clips = [active_vc, disabled_vc]
    n_active = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="in", clip_id=active_vc.id)
    n_disabled = Note(start_ticks=960, duration_ticks=480, pitch=64, lyric="off", clip_id=disabled_vc.id)
    vocal.notes = [n_active, n_disabled]
    b_active = Breath(start_ticks=480, duration_ticks=240)
    b_straddle = Breath(start_ticks=1800, duration_ticks=240)  # outside disabled_vc, straddles [0, 1920) -> tail [1920, 2040)
    b_disabled = Breath(start_ticks=1100, duration_ticks=120)  # inside disabled_vc [960, 1440)
    vocal.breaths = [b_active, b_straddle, b_disabled]

    snap = snapshot_contributing_sources(project, 0, 1920)
    assert none_clip.id in snap["audio_clip_ids"]
    assert snap["vocal_notes"] == {vocal.id: [n_active.id]}
    assert snap["vocal_breaths"] == {vocal.id: sorted([b_active.id, b_straddle.id])}

    # Drift in active breath must reject replacement.
    drifted = project.model_copy(deep=True)
    drifted.tracks[1].breaths.append(Breath(start_ticks=600, duration_ticks=100))
    with pytest.raises(ValueError, match="changed since"):
        validate_replacement_snapshot(drifted, snap)

    validate_replacement_snapshot(project, snap)
    counts = apply_enhancement_replacement(project, snap)
    assert counts["audio_clips_cut"] == 1
    assert counts["vocal_notes_removed"] == 1
    assert counts["vocal_breaths_removed"] == 2

    # Open-ended clip was trimmed cleanly to [1920, 7680).
    assert len(inst.clips) == 1 and inst.clips[0].start_ticks == 1920
    # Disabled vocal clip, disabled note, and disabled breath survived untouched; straddling breath kept tail.
    assert [c.id for c in vocal.vocal_clips] == [disabled_vc.id]
    assert [n.id for n in vocal.notes] == [n_disabled.id]
    remaining_breaths = sorted((b.start_ticks, b.duration_ticks) for b in vocal.breaths)
    assert remaining_breaths == [(1100, 120), (1920, 120)]


def test_master_solo_ignores_muted_or_sourceless_tracks_and_exports_video_stem(tmp_path, monkeypatch):
    sr = 24000
    wav = _write_wav(tmp_path / "tone.wav", np.ones((sr // 2, 2), dtype=np.float32) * 0.25, sr)

    # 1. Sourceless and muted Solo tracks must not silence audible tracks.
    project = Project(title="SoloRules", bpm=120.0)
    audible = project.add_track(Track(name="Audible", type=TrackType.AUDIO, volume=1.0))
    audible.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=480))
    empty_solo = project.add_track(Track(name="EmptySolo", type=TrackType.AUDIO, solo=True))
    muted_solo = project.add_track(Track(name="MutedSolo", type=TrackType.AUDIO, solo=True, mute=True))
    muted_solo.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=480))
    disabled_solo = project.add_track(Track(name="DisabledSolo", type=TrackType.AUDIO, solo=True))
    disabled_solo.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=480, disabled=True))
    project.video_track.solo = True  # sourceless video track solo

    tracks_out = audible_tracks(project)
    assert [t.id for t in tracks_out] == [audible.id, empty_solo.id, disabled_solo.id]

    captured = {}

    def fake_master(samples, output_path, sample_rate):
        captured["samples"] = samples.copy()
        _write_wav(output_path, samples, sample_rate)
        return output_path

    monkeypatch.setattr(master_module, "write_standards_compliant_master", fake_master)
    export_master_wav(project, tmp_path / "master.wav", sample_rate=sr)
    assert float(np.max(np.abs(captured["samples"]))) > 0.2

    # 2. Video-audio-only project exports embedded video stem in export_stems_zip.
    vid_file = tmp_path / "clip.mp4"
    vid_file.write_bytes(b"fake-mp4")
    vproj = Project(title="VideoStem", bpm=120.0)
    vproj.video_track.clip = VideoClip(path=str(vid_file), start_ticks=0, duration_ticks=480, has_audio=True, label="Scene")
    assert embedded_video_audio_audible(vproj) is True

    monkeypatch.setattr(
        master_module,
        "_decode_embedded_video_audio",
        lambda path, sample_rate: np.ones((sample_rate // 2, 2), dtype=np.float32) * 0.2,
    )
    stems_zip = tmp_path / "video_stems.zip"
    export_stems_zip(vproj, stems_zip, sample_rate=sr)
    with zipfile.ZipFile(stems_zip) as archive:
        names = archive.namelist()
        assert "00_Video_Track.wav" in names
        manifest = json.loads(archive.read("stems_manifest.json"))
        assert manifest["tracks"][0]["track_id"] == "video_track"
        assert manifest["tracks"][0]["file"] == "00_Video_Track.wav"


def test_write_standards_compliant_master_does_not_clobber_target_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "master.wav"
    target.write_bytes(b"PRIOR_VALID_MASTER")
    samples = np.ones((2400, 2), dtype=np.float32) * 0.5

    def fake_run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"CORRUPT_UNVALIDATED_OUTPUT")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(master_module.subprocess, "run", fake_run)
    monkeypatch.setattr(
        master_module,
        "_ffmpeg_loudness_measurement",
        lambda path: {"input_i": -5.0, "input_tp": 0.5, "input_lra": 4.0, "input_thresh": -15.0, "target_offset": 0.0},
    )

    with pytest.raises(RuntimeError, match="validation failed"):
        write_standards_compliant_master(samples, target, 24000)
    assert target.read_bytes() == b"PRIOR_VALID_MASTER"

    fresh = tmp_path / "nonexistent.wav"
    with pytest.raises(RuntimeError, match="validation failed"):
        write_standards_compliant_master(samples, fresh, 24000)
    assert not fresh.exists()


def test_karaoke_ass_bounded_int_gaps_center_stacking_and_header_duration(tmp_path, monkeypatch):
    # CAND-master-video-03: non-finite / overflow numbers never raise OverflowError.
    assert _bounded_int(float("inf"), 66, 36, 96) == 66
    assert _bounded_int(float("-inf"), 66, 36, 96) == 66
    assert _bounded_int(float("nan"), 66, 36, 96) == 66
    assert _bounded_int(True, 66, 36, 96) == 66

    # CAND-master-video-04: <=20ms gaps inside a phrase emit explicit timing advance.
    project = Project(title="Karaoke", bpm=120.0)
    lead = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    # 120 BPM @ 480 PPQ -> 960 ticks/sec -> 15 ticks = 15.625 ms (<= 20 ms).
    lead.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="one"))
    lead.add_note(Note(start_ticks=495, duration_ticks=480, pitch=62, lyric="two"))
    lead.add_note(Note(start_ticks=990, duration_ticks=480, pitch=64, lyric="three"))

    # CAND-master-video-05: multi-lane center lyrics use distinct \pos Y coordinates.
    harmony = project.add_track(Track(name="Harmony", type=TrackType.VOCAL))
    harmony.add_note(Note(start_ticks=240, duration_ticks=480, pitch=67, lyric="harm"))
    project.metadata = {"karaoke_style": {"lyric_position": "center", "lane_spacing": 76}}

    ass = build_karaoke_ass(project, duration=3.0)
    lead_line = next(line for line in ass.splitlines() if ",Lyrics,," in line and "one" in line)
    harm_line = next(line for line in ass.splitlines() if ",LyricsLane1,," in line and "harm" in line)
    assert "{\\k2}{\\kf" in lead_line or "{\\k1}{\\kf" in lead_line
    assert "\\pos(960,540)" in lead_line
    assert "\\pos(960,464)" in harm_line

    # CAND-master-video-06: export_lyrics_video uses sf.info header without calling read_audio.
    wav = _write_wav(tmp_path / "master.wav", np.zeros((24000, 2), dtype=np.float32), 24000)
    monkeypatch.setattr(master_module, "read_audio", lambda _p: (_ for _ in ()).throw(AssertionError("must not load full PCM")))
    captured_cmds = []

    def fake_run(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    export_lyrics_video(project, wav, tmp_path / "out.mp4")
    assert len(captured_cmds) == 1
    assert "-t" in captured_cmds[0] and "1.000" in captured_cmds[0]


def test_karaoke_long_unpunctuated_cjk_wrapping_and_vinyl_centering(tmp_path, monkeypatch):
    import math
    import re

    from bdf_studio.exporters.master import _estimate_ass_text_width, karaoke_vinyl_layout

    long_lyrics = (
        "夜色沿着窗台慢慢落下来城市霓虹映亮远方云层微风吹过街角树影轻轻晃动"
        "我们在安静旋律里听见星河缓缓流淌把所有未说完的心事都唱进今夜温柔的光里轻轻唱"
    )
    assert len(long_lyrics) == 71

    project = Project(title="Long CJK Karaoke", bpm=120.0)
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    for idx, ch in enumerate(long_lyrics):
        track.add_note(Note(start_ticks=idx * 120, duration_ticks=120, pitch=60, lyric=ch))
    project.metadata = {
        "karaoke_style": {
            "font_size": 68,
            "lyric_bold": True,
            "letter_spacing": 1,
            "outline_width": 4,
            "aspect_ratio": "16:9",
            "background_effect": "vinyl",
        }
    }

    ass = build_karaoke_ass(project, duration=12.0)
    style_line = next(line for line in ass.splitlines() if line.startswith("Style: Lyrics,"))
    style_fields = style_line.split(",")
    margin_l = int(style_fields[19])
    margin_r = int(style_fields[20])
    assert margin_l >= math.ceil(1920 * 0.08)
    assert margin_r >= math.ceil(1920 * 0.08)

    dialogues = [line for line in ass.splitlines() if line.startswith("Dialogue:") and ",Lyrics," in line]
    assert len(dialogues) >= 2
    usable_width = 1920 - 2 * margin_l
    reconstructed = []
    visual_line_count = 0
    for dialogue in dialogues:
        payload = dialogue.split(",,", 2)[-1]
        for visual_line in payload.split(r"\N"):
            plain = re.sub(r"\{[^}]*\}", "", visual_line)
            assert plain
            visual_line_count += 1
            assert _estimate_ass_text_width(plain, 68, 1, True) <= usable_width
            reconstructed.append(plain)
    assert visual_line_count >= 3
    assert "".join(reconstructed) == long_lyrics

    project.metadata["karaoke_style"]["aspect_ratio"] = "9:16"
    portrait_ass = build_karaoke_ass(project, duration=12.0)
    portrait_style = next(line for line in portrait_ass.splitlines() if line.startswith("Style: Lyrics,"))
    assert int(portrait_style.split(",")[19]) >= math.ceil(1080 * 0.08)

    for width, height in ((1920, 1080), (1080, 1920)):
        layout = karaoke_vinyl_layout(width, height)
        assert abs((layout["ring_x"] + layout["ring_size"] / 2) - width / 2) <= 1.0
        assert abs((layout["vinyl_x"] + layout["vinyl_size"] / 2) - width / 2) <= 1.0

    project.metadata["karaoke_style"]["aspect_ratio"] = "16:9"
    wav_path = _write_wav(tmp_path / "vinyl_master.wav", np.zeros((24000, 2), dtype=np.float32), 24000)
    captured: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        captured.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    export_lyrics_video(project, wav_path, tmp_path / "vinyl.mp4")
    assert len(captured) == 1
    fc = captured[0][captured[0].index("-filter_complex") + 1]
    expected = karaoke_vinyl_layout(1920, 1080)
    assert f"[spectrumguide]overlay=x={expected['ring_x']}:y={expected['ring_y']}" in fc
    assert f"[vinylspin]overlay=x={expected['vinyl_x']}:y={expected['vinyl_y']}" in fc


def test_video_core_and_export_contracts_with_mocked_ffmpeg(tmp_path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"mock-video")
    media = tmp_path / "media"

    def fake_probe_run(cmd, **kwargs):
        if Path(cmd[0]).name == "ffprobe":
            payload = {
                "format": {"duration": "2.0", "format_name": "mp4"},
                "streams": [
                    {"codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720, "avg_frame_rate": "30/1"},
                    {"codec_type": "audio", "channels": 6},
                ],
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(video_module.subprocess, "run", fake_probe_run)

    # CHILD-VIDEO-01 & 02: detach carries mixer state and passes -ac 2 downmix.
    project = Project(title="VideoCore", bpm=120.0)
    import_video_clip(project, src, media, start_ticks=0)
    configure_video_track(project, mute=True, solo=True, volume=0.42)

    detach_cmds = []

    def fake_detach_run(cmd, **kwargs):
        detach_cmds.append(list(cmd))
        _write_wav(Path(cmd[-1]), np.zeros((2400, 2), dtype=np.float32), 24000)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(video_module.subprocess, "run", fake_detach_run)
    detached = detach_video_audio(project, media)
    assert "-ac" in detach_cmds[0] and detach_cmds[0][detach_cmds[0].index("-ac") + 1] == "2"
    detached_track = next(t for t in project.tracks if any(c.id == detached.id for c in t.clips))
    assert detached_track.mute is True and detached_track.solo is True and detached_track.volume == pytest.approx(0.42)

    # CHILD-VIDEO-03: reattach rejects non-timing edits and preserves unrelated track content.
    unrelated = MidiClip(name="Unrelated", start_ticks=0, duration_ticks=480, notes=[MidiNote(start_ticks=0, duration_ticks=240, pitch=60)])
    detached_track.midi_clips.append(unrelated)
    detached.offset_ticks = 120
    with pytest.raises(ValueError, match="offset_ticks"):
        reattach_video_audio(project)
    detached.offset_ticks = 0
    detached_track.effects.append(EffectInstance(eq3=EQ3Settings()))
    with pytest.raises(ValueError, match="track_effects"):
        reattach_video_audio(project)
    detached_track.effects.clear()

    reattach_video_audio(project)
    assert detached_track in project.tracks
    assert len(detached_track.midi_clips) == 1

    # CHILD-VIDEO-05: configure_video_track and replace_video_clip roll back cleanly.
    configure_video_track(project, visible=True, mute=False, solo=False, volume=0.8)
    with pytest.raises(ValueError, match="volume"):
        configure_video_track(project, visible=False, volume=9.0)
    assert project.video_track.visible is True

    bad_src = tmp_path / "bad.mp4"
    bad_src.write_bytes(b"bad")
    monkeypatch.setattr(video_module.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="invalid"))
    before_clip = project.video_track.clip.model_copy(deep=True)
    with pytest.raises(ValueError, match="not readable"):
        replace_video_clip(project, bad_src, media, move_source=True)
    assert project.video_track.clip.model_dump() == before_clip.model_dump()
    # CHILD-VIDEO-04: failed move_source import/replace preserves source file.
    assert bad_src.exists()

    # CHILD-VIDEO-04: import with move_source=True checks size/decodability before moving.
    project2 = Project(title="MoveImport", bpm=120.0)
    with pytest.raises(ValueError, match="not readable"):
        import_video_clip(project2, bad_src, media, move_source=True)
    assert bad_src.exists()

    # CHILD-VIDEO-09: wrap OSError/TimeoutExpired cleanly in core/video.py and exporters/video.py.
    monkeypatch.setattr(video_module.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError("no ffprobe")))
    with pytest.raises(ValueError, match="probe failed"):
        probe_video(src)

    monkeypatch.setattr(video_exporter_module.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("ffprobe", 30)))
    with pytest.raises(RuntimeError, match="ffprobe invocation failed"):
        probe_video_export_source(src)

    # CHILD-VIDEO-06: export_project_video writes to temp sibling and keeps prior output on failure.
    monkeypatch.setattr(video_module.subprocess, "run", fake_probe_run)
    monkeypatch.setattr(video_exporter_module, "probe_video_export_source", lambda _p: {"format_name": "mp4", "duration_seconds": 2.0, "width": 1280, "height": 720, "codec": "h264", "frame_rate": 30.0})
    monkeypatch.setattr(video_exporter_module, "export_master_wav", lambda proj, out, **kw: _write_wav(out, np.zeros((2400, 2), dtype=np.float32), 24000))

    prior_export = tmp_path / "exported.mp4"
    prior_export.write_bytes(b"VALID_PRIOR_VIDEO")

    def failing_export_run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"PARTIAL_GARBAGE")
        return SimpleNamespace(returncode=1, stdout="", stderr="boom")

    monkeypatch.setattr(video_exporter_module.subprocess, "run", failing_export_run)
    with pytest.raises(RuntimeError, match="Export Video failed"):
        export_project_video(project, prior_export, range_mode="video", settings=VideoExportSettings())
    assert prior_export.read_bytes() == b"VALID_PRIOR_VIDEO"

    monkeypatch.setattr(video_exporter_module.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError("no ffmpeg")))
    with pytest.raises(RuntimeError, match="invocation failed"):
        export_project_video(project, prior_export, range_mode="video", settings=VideoExportSettings())
    assert prior_export.read_bytes() == b"VALID_PRIOR_VIDEO"

    def ok_export_run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"X" * 200)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(video_exporter_module.subprocess, "run", ok_export_run)
    export_project_video(project, prior_export, range_mode="video", settings=VideoExportSettings())
    assert prior_export.read_bytes() == b"X" * 200


def test_speech_validation_splitting_preview_cleanup_and_mentions(tmp_path):
    # CHILD-SPEECH-02: falsy invalid values must reject, not silently coalesce.
    for bad_row in [
        {"voice": "en_US-lessac-medium", "text": "hello", "speed": 0},
        {"voice": "en_US-lessac-medium", "text": "hello", "speed": 0.0},
        {"voice": "en_US-lessac-medium", "text": "hello", "speed": ""},
        {"voice": "en_US-lessac-medium", "text": "hello", "pitch": ""},
    ]:
        with pytest.raises(ValueError):
            validate_storyboard_rows([bad_row])

    # CHILD-SPEECH-03: non-numeric field types raise ValueError (not TypeError).
    for bad_type_row in [
        {"voice": "en_US-lessac-medium", "text": "hello", "speed": ["bad"]},
        {"voice": "en_US-lessac-medium", "text": "hello", "pitch": {"x": 1}},
        {"voice": "en_US-lessac-medium", "text": "hello", "pause_after_ms": True},
        {"voice": "en_US-lessac-medium", "text": "hello", "speed": float("nan")},
        {"voice": 123, "text": "hello"},
        {"voice": "en_US-lessac-medium", "text": ["hello"]},
    ]:
        with pytest.raises(ValueError):
            validate_storyboard_rows([bad_type_row])
        with pytest.raises(ValueError):
            save_speech_storyboard_rows(tmp_path, "proj-1", [bad_type_row])

    # CHILD-SPEECH-04: 3000-char scripts split into valid <= 1200-char storyboard rows.
    long_script = ("Sentence number one is clear. " * 95)[:2950]
    rows = storyboard_rows_from_script(long_script, "en_US-lessac-medium")
    assert len(rows) >= 3
    assert all(len(row["text"]) <= MAX_SPEECH_ROW_CHARACTERS for row in rows)
    assert save_speech_storyboard_rows(tmp_path, "proj-1", rows) == rows

    spaceless = "a" * 3000
    spaceless_rows = storyboard_rows_from_script(spaceless, "en_US-lessac-medium")
    assert [len(row["text"]) for row in spaceless_rows] == [1200, 1200, 600]

    # CHILD-SPEECH-05: failed preview cleans staged temp files and preserves/avoids target.
    class FailingEngine:
        def synthesize_storyboard(self, out_path: Path, rows):
            out_path.write_bytes(b"corrupt-partial")
            raise RuntimeError("synth boom")

    preview_target = tmp_path / "preview.wav"
    preview_target.write_bytes(b"PRIOR_PREVIEW")
    with pytest.raises(RuntimeError, match="synth boom"):
        synthesize_speech_line_preview(FailingEngine(), preview_target, "en_US-lessac-medium", "hi")
    assert preview_target.read_bytes() == b"PRIOR_PREVIEW"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("openace-speech-preview")] == []

    # CHILD-SPEECH-06: consistent @mention parsing for malformed mentions vs prose.
    for malformed in ("@en_US-lessac hello", "@en_US-ryan-medium-extra hello", "@en_US-lessac-medium ok @en_US-lessac bad"):
        with pytest.raises(ValueError, match="unknown speech speaker mention"):
            parse_speech_script(malformed, "en_US-lessac-medium")

    prose_only = parse_speech_script("Contact alice@example-domain.com or @team-lead today.", "en_US-lessac-medium")
    prose_with_mention = parse_speech_script("@en_US-ryan-medium Contact alice@example-domain.com or @team-lead today.", "en_US-lessac-medium")
    assert len(prose_only) == 1 and "@team-lead" in prose_only[0].text
    assert len(prose_with_mention) == 1 and prose_with_mention[0].voice == "en_US-ryan-medium"
    assert "alice@example-domain.com" in prose_with_mention[0].text


def test_cand_effects_fx_04_loop_ready_one_frame_rounding_tolerance():
    from bdf_studio.core.soundloop import apply_loop_ready_crossfade

    sr = 24000
    loop_frames = 24000
    crossfade_ms = 50.0  # 1200 frames -> required = 25200
    one_frame_short = np.linspace(-0.5, 0.5, loop_frames + 1199, dtype=np.float32)
    folded = apply_loop_ready_crossfade(one_frame_short, sr, loop_frames, crossfade_ms)
    assert len(folded) == loop_frames

    two_frames_short = np.linspace(-0.5, 0.5, loop_frames + 1198, dtype=np.float32)
    with pytest.raises(ValueError, match="loop-ready crossfade requires"):
        apply_loop_ready_crossfade(two_frames_short, sr, loop_frames, crossfade_ms)
