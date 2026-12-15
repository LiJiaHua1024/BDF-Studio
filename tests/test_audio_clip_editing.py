from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.audio import read_audio
from bdf_studio.core.audio_editing import (
    analyze_clip_tempo,
    process_audio_clip,
    reset_clip_warp_markers,
    retarget_warp_markers_for_tempo_change,
    set_clip_start_at_warp_position,
    set_clip_warp_enabled,
    set_clip_warp_mode,
    slide_clip_warp,
    sync_clip_warp_to_project,
    update_clip_warp_markers,
    visible_clip_audio,
)
from bdf_studio.core.models import (
    AudioClip,
    Project,
    TempoPoint,
    TimedLyric,
    Track,
    TrackType,
    WarpMarker,
)


def write_input(path: Path, samples: np.ndarray, sr: int = 24000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), samples.astype(np.float32), sr, subtype="PCM_24")


def clip_project(tmp_path: Path, samples: np.ndarray, *, sr: int = 24000, duration_ticks: int = 960, offset_ticks: int = 0) -> tuple[Project, AudioClip]:
    source = tmp_path / "source.wav"
    write_input(source, samples, sr)
    project = Project(title="clip edit", bpm=120.0)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(source), start_ticks=960, duration_ticks=duration_ticks, offset_ticks=offset_ticks)
    track.clips.append(clip)
    return project, clip


def test_visible_clip_audio_extracts_exact_offset_segment(tmp_path):
    sr = 24000
    samples = np.arange(sr * 2, dtype=np.float32)[:, None].repeat(2, axis=1) / sr
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=480, offset_ticks=240)
    segment, out_sr, offset, visible = visible_clip_audio(project, clip)
    assert out_sr == sr
    assert offset == pytest.approx(0.25)
    assert visible == pytest.approx(0.5)
    assert len(segment) == sr // 2
    np.testing.assert_allclose(segment[:8, 0], samples[int(0.25 * sr) : int(0.25 * sr) + 8, 0], atol=2e-4)


def test_normalize_bakes_minus_three_db_peak_without_touching_original(tmp_path):
    sr = 24000
    t = np.arange(sr) / sr
    samples = (0.1 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960)
    original_path = Path(clip.path)
    before = original_path.read_bytes()
    updated, output, _ = process_audio_clip(project, clip, "normalize", tmp_path / "uploads")
    assert output is not None and output.exists()
    assert original_path.read_bytes() == before
    processed, out_sr = read_audio(output)
    assert out_sr == sr
    assert len(processed) == sr
    assert float(np.max(np.abs(processed))) == pytest.approx(10 ** (-3 / 20), abs=2e-4)
    assert updated.path == str(output)
    assert updated.offset_ticks == 0
    assert updated.duration_ticks == 960
    assert updated.processing_history[-1]["operation"] == "normalize"
    assert updated.processing_history[-1]["target_peak_dbfs"] == -3.0


def test_reverse_active_warp_mirrors_audio_markers_fades_and_crop(tmp_path):
    sr = 24000
    samples = np.zeros((sr * 2, 2), dtype=np.float32)
    for position in (0.25, 1.7):
        start = int(position * sr)
        length = int(0.02 * sr)
        t = np.arange(length) / sr
        click = 0.8 * np.sin(2 * np.pi * 1800 * t) * np.exp(-t * 150)
        samples[start : start + length, 0] = click
        samples[start : start + length, 1] = click
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=1920)
    clip.analyzed_bpm = 117.5
    clip.fade_in_ticks = 100
    clip.fade_out_ticks = 200
    clip.transcribed_lyrics = [TimedLyric(text="hi", start=0.2, end=0.5)]
    clip.beat_times = [0.25, 1.25]
    clip.downbeat_times = [0.25]
    markers = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=1.0, target_seconds=1.4),
        WarpMarker(source_seconds=2.0, target_seconds=2.5),
    ]
    warped, first_proxy = update_clip_warp_markers(project, clip, markers, tmp_path / "uploads")
    assert first_proxy is not None
    # Crop output graph [0.25,2.0] while keeping the same arrangement start. A true
    # reverse must mirror this to [0.5,2.25] without moving or resizing the clip.
    warped.offset_ticks = 240
    warped.duration_ticks = 1680
    pre_proxy, _ = read_audio(warped.path)
    pre_words = [(item.start, item.end) for item in warped.transcribed_lyrics]
    original_start = warped.start_ticks
    original_duration = warped.duration_ticks

    updated, output, analyzed = process_audio_clip(project, warped, "reverse", tmp_path / "uploads")

    assert output is not None and output.exists()
    assert analyzed == 117.5
    assert updated.warp_active is True
    assert updated.start_ticks == original_start
    assert updated.duration_ticks == original_duration
    assert updated.offset_ticks == 480
    assert updated.fade_in_ticks == 200
    assert updated.fade_out_ticks == 100
    assert updated.warp_slide_seconds == 0.0
    assert updated.warp_source is not None
    reference_path = Path(updated.warp_source["path"])
    assert reference_path.exists() and reference_path != Path(first_proxy)
    reference, reference_sr = read_audio(reference_path)
    assert reference_sr == sr
    np.testing.assert_allclose(reference[:, 0], samples[::-1, 0], atol=2e-4)
    assert [(item.source_seconds, item.target_seconds) for item in updated.warp_markers] == [
        (0.0, 0.0),
        (1.0, pytest.approx(1.1)),
        (2.0, 2.5),
    ]
    assert all(item.target_ticks is not None for item in updated.warp_markers)
    assert updated.warp_source["beat_times"] == [0.75, 1.75]
    assert updated.warp_source["downbeat_times"] == [1.75]
    post_words = [(item.start, item.end) for item in updated.transcribed_lyrics]
    assert post_words[0][0] == pytest.approx(2.5 - pre_words[0][1], abs=0.002)
    assert post_words[0][1] == pytest.approx(2.5 - pre_words[0][0], abs=0.002)

    post_proxy, _ = read_audio(updated.path)
    assert len(post_proxy) == int(round(2.5 * sr))

    def transient_centers(audio):
        envelope = np.max(np.abs(audio), axis=1)
        indices = np.where(envelope > 0.15)[0]
        groups = np.split(indices, np.where(np.diff(indices) > sr // 20)[0] + 1)
        return sorted(float(np.mean(group)) / sr for group in groups if len(group))

    pre_centers = transient_centers(pre_proxy)
    post_centers = transient_centers(post_proxy)
    assert len(pre_centers) == len(post_centers) == 2
    for before, after in zip(pre_centers, reversed(post_centers), strict=False):
        assert after == pytest.approx(2.5 - before, abs=0.03)

    # The reversed clip remains a live warp object rather than a frozen print: its
    # mirrored markers can still be edited and re-rendered.
    continued, continued_output = update_clip_warp_markers(
        project,
        updated,
        [
            updated.warp_markers[0],
            updated.warp_markers[1].model_copy(update={"target_seconds": 1.2}),
            updated.warp_markers[2],
        ],
        tmp_path / "uploads",
    )
    assert continued_output is not None and continued.warp_active is True
    assert continued.warp_markers[1].target_seconds == pytest.approx(1.2)
    assert any(item.get("operation") == "reverse" and item.get("trim_range") == "mirrored" for item in updated.processing_history)


def test_reverse_bakes_visible_segment_and_retimes_fades_and_words(tmp_path):
    sr = 24000
    samples = np.linspace(-0.5, 0.5, sr, dtype=np.float32)[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960)
    clip.fade_in_ticks = 120
    clip.fade_out_ticks = 240
    clip.transcribed_lyrics = [TimedLyric(text="hello", start=0.2, end=0.45)]
    updated, output, _ = process_audio_clip(project, clip, "reverse", tmp_path / "uploads")
    assert output is not None
    processed, _ = read_audio(output)
    np.testing.assert_allclose(processed[:, 0], samples[::-1, 0], atol=2e-4)
    assert updated.fade_in_ticks == 240
    assert updated.fade_out_ticks == 120
    assert updated.transcribed_lyrics[0].start == pytest.approx(0.55, abs=0.001)
    assert updated.transcribed_lyrics[0].end == pytest.approx(0.8, abs=0.001)


def test_pitch_shift_uses_rubberband_and_preserves_duration(tmp_path):
    sr = 24000
    t = np.arange(sr) / sr
    samples = (0.35 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960)
    updated, output, _ = process_audio_clip(project, clip, "pitch_shift", tmp_path / "uploads", pitch_semitones=2.0)
    assert output is not None
    processed, _ = read_audio(output)
    assert len(processed) == sr
    assert updated.duration_ticks == 960
    mono = processed[int(0.1 * sr) : int(0.9 * sr), 0]
    centered = mono - float(np.mean(mono))
    autocorrelation = np.correlate(centered, centered, "full")[len(centered) - 1 :]
    lo, hi = int(sr / 300), int(sr / 200)
    lag = lo + int(np.argmax(autocorrelation[lo:hi]))
    peak_frequency = sr / lag
    assert peak_frequency == pytest.approx(220 * 2 ** (2 / 12), abs=1.0)
    assert peak_frequency > 235
    assert updated.processing_history[-1]["formant"] == "preserved"


def test_time_stretch_changes_real_duration_and_scales_words_and_fades(tmp_path):
    sr = 24000
    t = np.arange(sr) / sr
    samples = (0.3 * np.sign(np.sin(2 * np.pi * 4 * t)))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960)
    clip.fade_in_ticks = 240
    clip.fade_out_ticks = 240
    clip.transcribed_lyrics = [TimedLyric(text="la", start=0.2, end=0.4)]
    updated, output, _ = process_audio_clip(project, clip, "time_stretch", tmp_path / "uploads", tempo_factor=1.5)
    assert output is not None
    processed, _ = read_audio(output)
    assert len(processed) == int(round(sr / 1.5))
    assert updated.duration_ticks == project.seconds_to_ticks_from(clip.start_ticks, len(processed) / sr)
    assert updated.duration_ticks < 960
    assert updated.transcribed_lyrics[0].start == pytest.approx(0.2 / 1.5, abs=0.002)
    assert updated.transcribed_lyrics[0].end == pytest.approx(0.4 / 1.5, abs=0.002)
    assert updated.fade_in_ticks == 160
    assert updated.fade_out_ticks == 160


def test_analyze_tempo_detects_click_rate_and_rejects_silence(tmp_path):
    sr = 24000
    click = np.zeros(sr * 4, dtype=np.float32)
    interval = 60 / 100
    for index in range(int(4 / interval)):
        start = int(index * interval * sr)
        length = int(0.02 * sr)
        click[start : start + length] = np.hanning(length) * 0.8
    project, clip = clip_project(tmp_path, click[:, None].repeat(2, axis=1), sr=sr, duration_ticks=1920)
    bpm = analyze_clip_tempo(project, clip)
    assert bpm == pytest.approx(100, abs=2.5)

    silent_project, silent_clip = clip_project(tmp_path / "silent", np.zeros((sr * 2, 2), dtype=np.float32), sr=sr)
    with pytest.raises(ValueError, match="rhythmic onsets"):
        analyze_clip_tempo(silent_project, silent_clip)


def test_fixed_boundary_warp_retimes_audio_words_and_restores_original(tmp_path):
    sr = 24000
    duration_ticks = 1920  # 2s at 120 BPM / 480 PPQ
    samples = np.zeros((sr * 2, 2), dtype=np.float32)
    for at in (0.2, 0.7, 1.5):
        center = int(at * sr)
        for index in range(center, min(len(samples), center + 50)):
            samples[index] = 0.8 * np.sin(2 * np.pi * 900 * (index - center) / sr)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=duration_ticks)
    original_path = str(clip.path)
    clip.transcribed_lyrics = [TimedLyric(text="hey", start=0.2, end=0.4)]
    clip.beat_times = [0.2, 0.7, 1.5]
    clip.downbeat_times = [0.2]
    markers = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=0.7, target_seconds=1.2),
        WarpMarker(source_seconds=2.0, target_seconds=2.0),
    ]
    clip.warp_mode = "smooth"
    updated, output = update_clip_warp_markers(project, clip, markers, tmp_path / "uploads")
    assert output is not None and output.exists()
    assert updated.warp_active is True
    assert updated.path != original_path
    assert updated.warp_source is not None
    assert updated.processing_history[-1]["transients"] == "smooth"
    assert updated.duration_ticks == duration_ticks
    processed, out_sr = read_audio(output)
    assert out_sr == sr
    assert len(processed) == sr * 2
    mono = np.max(np.abs(processed), axis=1)

    def envelope_peak(center_seconds: float) -> float:
        center = int(center_seconds * sr)
        return float(np.max(mono[max(0, center - int(0.035 * sr)) : min(len(mono), center + int(0.08 * sr))]))

    # The first segment is slowed by 0.7/1.2, moving the 0.2s click later;
    # the final segment is compressed by 1.3/0.8, pulling the 1.5s click earlier.
    assert envelope_peak(0.343) > 0.2
    assert envelope_peak(1.2) > 0.2  # boundary-position downbeat transient survives processing
    assert envelope_peak(1.692) > 0.2
    assert updated.transcribed_lyrics[0].start == pytest.approx(0.343, abs=0.004)
    assert updated.transcribed_lyrics[0].end == pytest.approx(0.686, abs=0.004)
    assert updated.beat_times[0] == pytest.approx(0.343, abs=0.004)
    assert updated.beat_times[1] == pytest.approx(1.2, abs=0.004)

    restored, proxy = set_clip_warp_enabled(project, updated, False, tmp_path / "uploads")
    assert proxy is None
    assert restored.warp_active is False
    assert restored.path == original_path
    assert restored.offset_ticks == 0
    assert restored.duration_ticks == duration_ticks
    assert restored.transcribed_lyrics[0].start == pytest.approx(0.2)
    assert restored.warp_markers[1].target_seconds == pytest.approx(1.2)

    # Reset while warp is off is the explicit recovery path after a trim: it
    # rebases marker endpoints and drops the stale pre-warp snapshot.
    restored.duration_ticks = 960
    reset_clip_warp_markers(project, restored, tmp_path / "uploads")
    assert restored.warp_source is None
    assert restored.warp_markers[-1].source_seconds == pytest.approx(1.0)
    reenabled, proxy = set_clip_warp_enabled(project, restored, True, tmp_path / "uploads")
    assert proxy is None
    assert reenabled.warp_active is True


def test_boundary_changing_warp_end_marker_updates_clip_duration_and_reset_restores_input_span(tmp_path):
    sr = 24000
    duration_ticks = 1920  # 2s at 120 BPM / 480 PPQ
    samples = np.zeros((sr * 2, 2), dtype=np.float32)
    for at in (0.5, 1.5):
        center = int(at * sr)
        samples[center : center + 48] = 0.7 * np.sin(2 * np.pi * 900 * np.arange(48) / sr)[:, None]
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=duration_ticks)
    original_path = str(clip.path)
    clip.transcribed_lyrics = [TimedLyric(text="hey", start=1.5, end=1.8)]
    markers = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=1.0, target_seconds=0.5),
        WarpMarker(source_seconds=2.0, target_seconds=1.2),
    ]
    updated, output = update_clip_warp_markers(project, clip, markers, tmp_path / "uploads")
    assert output is not None and output.exists()
    assert updated.duration_ticks == 1152  # 1.2s from the clip start at 120 BPM
    assert project.tick_duration_seconds(updated.start_ticks, updated.duration_ticks) == pytest.approx(1.2)
    processed, _ = read_audio(output)
    assert len(processed) == int(sr * 1.2)
    assert updated.warp_markers[-1].source_seconds == pytest.approx(2.0)
    assert updated.warp_markers[-1].target_seconds == pytest.approx(1.2)
    assert updated.transcribed_lyrics[0].start == pytest.approx(0.85, abs=0.004)

    disabled, proxy = set_clip_warp_enabled(project, updated, False, tmp_path / "uploads")
    assert proxy is None
    assert disabled.path == original_path
    assert disabled.duration_ticks == duration_ticks

    enabled, proxy = set_clip_warp_enabled(project, disabled, True, tmp_path / "uploads")
    assert proxy is not None
    assert enabled.duration_ticks == 1152
    reset, reset_output = reset_clip_warp_markers(project, enabled, tmp_path / "uploads")
    assert reset_output is not None
    assert reset.duration_ticks == duration_ticks
    assert reset.warp_markers[-1].source_seconds == pytest.approx(2.0)
    assert reset.warp_markers[-1].target_seconds == pytest.approx(2.0)


def test_identity_warp_snapshot_allows_trim_before_first_render(tmp_path):
    sr = 24000
    samples = np.ones((sr * 9, 2), dtype=np.float32) * 0.08
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=7680)
    enabled, output = set_clip_warp_enabled(project, clip, True, tmp_path / "uploads")
    assert output is None  # identity warp still avoids a redundant render
    assert enabled.warp_source is not None
    # Trim the independent output crop before any proxy exists.
    enabled.start_ticks += 240
    enabled.offset_ticks += 240
    enabled.duration_ticks = 7200
    markers = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=2.0, target_seconds=2.0),
        WarpMarker(source_seconds=8.0, target_seconds=8.0),
    ]
    updated, rendered = update_clip_warp_markers(project, enabled, markers, tmp_path / "uploads")
    assert rendered is not None
    assert updated.start_ticks == 1200
    assert updated.offset_ticks == 240
    assert updated.duration_ticks == 7200
    assert updated.warp_source["duration_ticks"] == 7680


def test_first_proxy_rebases_output_crop_off_nonzero_unwarped_offset(tmp_path):
    sr = 24000
    samples = np.ones((sr * 10, 2), dtype=np.float32) * 0.08
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=7680, offset_ticks=289)
    enabled, _ = set_clip_warp_enabled(project, clip, True, tmp_path / "uploads")
    enabled.start_ticks += 250
    enabled.offset_ticks += 250  # 289 unwarped trim + 250 output crop before proxy
    enabled.duration_ticks = 7000
    markers = [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=2.0, target_seconds=2.0), WarpMarker(source_seconds=8.0, target_seconds=8.0)]
    updated, output = update_clip_warp_markers(project, enabled, markers, tmp_path / "uploads")
    assert output is not None
    assert updated.offset_ticks == 250
    assert updated.start_ticks == 1210
    assert updated.duration_ticks == 7000


def test_warp_output_trim_survives_marker_rerender(tmp_path):
    sr = 24000
    samples = np.ones((sr * 5, 2), dtype=np.float32) * 0.08
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=3840)
    markers = [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=4.0, target_seconds=4.0)]
    warped, _ = update_clip_warp_markers(project, clip, markers, tmp_path / "uploads")
    # Crop the rendered output graph independently: start at graph 1s, end at graph 2s.
    warped.start_ticks += 960
    warped.offset_ticks += 960
    warped.duration_ticks = 960
    next_markers = [item.model_copy(deep=True) for item in warped.warp_markers]
    next_markers.insert(1, WarpMarker(source_seconds=2.0, target_seconds=2.4))
    updated, output = update_clip_warp_markers(project, warped, next_markers, tmp_path / "uploads")
    assert output is not None
    assert updated.start_ticks == 1920
    assert updated.offset_ticks == 960
    assert updated.duration_ticks == 960


def test_following_output_trim_extends_with_boundary_warp(tmp_path):
    sr = 24000
    samples = np.ones((sr * 6, 2), dtype=np.float32) * 0.08
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=3840)
    markers = [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=4.0, target_seconds=4.0)]
    warped, _ = update_clip_warp_markers(project, clip, markers, tmp_path / "uploads")
    # Start-cropped at 1s but still following the graph end at 4s.
    warped.start_ticks += 960
    warped.offset_ticks += 960
    warped.duration_ticks = 2880
    extended = [item.model_copy(update={"target_seconds": 5.0}) if item.source_seconds == 4.0 else item for item in warped.warp_markers]
    updated, _ = update_clip_warp_markers(project, warped, extended, tmp_path / "uploads")
    assert updated.start_ticks == 1920
    assert updated.offset_ticks == 960
    assert updated.duration_ticks == 3840  # new 5s graph end minus the 1s independent start crop


def test_single_marker_slide_translates_audio_without_stretching_or_boundary_change(tmp_path):
    sr = 24000
    duration_ticks = 1920  # 2s at 120 BPM
    samples = np.zeros((sr * 3, 2), dtype=np.float32)
    center = int(1.0 * sr)
    samples[center : center + 48] = 0.8 * np.sin(2 * np.pi * 900 * np.arange(48) / sr)[:, None]
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=duration_ticks)
    clip.warp_active = True
    clip.warp_markers = [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=2.0, target_seconds=2.0)]

    slid, output = slide_clip_warp(project, clip, 0.5, tmp_path / "uploads")
    audio, out_sr = read_audio(output)
    assert out_sr == sr
    assert len(audio) == sr * 2
    assert slid.duration_ticks == duration_ticks
    mono = audio[:, 0]
    peak_index = int(np.argmax(np.abs(mono)))
    assert peak_index / sr == pytest.approx(1.5, abs=0.004)
    assert np.max(np.abs(audio[: int(1.2 * sr)])) < 0.01
    assert np.max(np.abs(audio[int(1.7 * sr) :])) < 0.01
    assert slid.warp_slide_seconds == pytest.approx(0.5)

    negative, negative_output = slide_clip_warp(project, slid, -0.5, tmp_path / "uploads")
    negative_audio, _ = read_audio(negative_output)
    assert int(np.argmax(np.abs(negative_audio[:, 0]))) / sr == pytest.approx(0.5, abs=0.004)
    assert negative.duration_ticks == duration_ticks


def test_adding_constraint_after_slide_materializes_truthful_pin(tmp_path):
    sr = 24000
    samples = np.ones((sr * 3, 2), dtype=np.float32) * 0.05
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=1920)
    clip.warp_active = True
    clip.warp_markers = [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=2.0, target_seconds=2.0)]
    slid, _ = slide_clip_warp(project, clip, 0.5, tmp_path / "uploads")
    markers = [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.2, target_seconds=1.4), WarpMarker(source_seconds=2.0, target_seconds=2.0)]
    updated, _ = update_clip_warp_markers(project, slid, markers, tmp_path / "uploads")
    assert any(item.source_seconds == pytest.approx(0.5) and item.target_seconds == pytest.approx(0.5) for item in updated.warp_markers)
    assert len(updated.warp_markers) == 4


def test_negative_slide_pin_is_preserved_when_first_constraint_is_added(tmp_path):
    sr = 24000
    samples = np.ones((sr * 3, 2), dtype=np.float32) * 0.05
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=1920)
    clip.warp_active = True
    clip.warp_markers = [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=2.0, target_seconds=2.0)]
    slid, _ = slide_clip_warp(project, clip, -0.5, tmp_path / "uploads")
    markers = [WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.2, target_seconds=1.4), WarpMarker(source_seconds=2.0, target_seconds=2.0)]
    updated, _ = update_clip_warp_markers(project, slid, markers, tmp_path / "uploads")
    assert any(item.source_seconds == pytest.approx(-0.5) and item.target_seconds == pytest.approx(-0.5) for item in updated.warp_markers)


def test_set_as_clip_start_rebases_crop_and_preserves_out_of_range_markers(tmp_path):
    sr = 24000
    duration_ticks = 3840  # 4s at 120 BPM / 480 PPQ
    samples = np.zeros((sr * 4, 2), dtype=np.float32)
    for at in (0.5, 1.5, 3.0):
        center = int(at * sr)
        samples[center : center + 48] = 0.7 * np.sin(2 * np.pi * 900 * np.arange(48) / sr)[:, None]
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=duration_ticks)
    original_path = str(clip.path)
    markers = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=1.0, target_seconds=1.5),
        WarpMarker(source_seconds=4.0, target_seconds=4.0),
    ]
    warped, _ = update_clip_warp_markers(project, clip, markers, tmp_path / "uploads")
    updated, output = set_clip_start_at_warp_position(project, warped, 1.0, tmp_path / "uploads")
    assert output is not None and output.exists()
    assert updated.start_ticks == 960
    assert updated.duration_ticks == 2880  # old 4s output end minus the 1s cut target
    assert len(read_audio(output)[0]) == sr * 3
    assert updated.warp_source is not None
    assert updated.warp_source["offset_ticks"] == 640
    assert updated.warp_source["duration_ticks"] == 3200
    assert any(item.source_seconds < 0 and item.target_seconds < 0 for item in updated.warp_markers)
    active = [item for item in sorted(updated.warp_markers, key=lambda marker: marker.source_seconds) if item.source_seconds >= -0.0005]
    assert active[0].source_seconds == pytest.approx(0.0)
    assert active[0].target_seconds == pytest.approx(0.0)
    assert active[-1].source_seconds == pytest.approx(3.333333, abs=0.00001)
    assert active[-1].target_seconds == pytest.approx(3.0, abs=0.00001)
    assert any(item.get("operation") == "set_clip_start" for item in updated.processing_history if isinstance(item, dict))

    disabled, _ = set_clip_warp_enabled(project, updated, False, tmp_path / "uploads")
    assert disabled.path == original_path
    assert disabled.offset_ticks == 640
    assert disabled.duration_ticks == 3200


def test_implicit_warp_end_translates_tail_until_explicitly_pinned(tmp_path):
    sr = 24000
    samples = np.ones((sr * 3, 2), dtype=np.float32) * 0.08
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=2880)
    initial = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=3.0, target_seconds=3.0),
    ]
    warped, _ = update_clip_warp_markers(project, clip, initial, tmp_path / "uploads")

    dragged = [
        warped.warp_markers[0],
        WarpMarker(source_seconds=1.0, target_seconds=1.5),
        warped.warp_markers[1],
    ]
    translated, output = update_clip_warp_markers(project, warped, dragged, tmp_path / "uploads")
    assert output is not None
    assert [(item.source_seconds, item.target_seconds) for item in translated.warp_markers] == [
        (0.0, 0.0),
        (1.0, 1.5),
        (3.0, 3.5),
    ]
    assert project.tick_duration_seconds(translated.start_ticks, translated.duration_ticks) == pytest.approx(3.5)

    # Dragging the end away from that natural position makes it an explicit user
    # pin: later interior edits no longer move it.
    pinned = [
        translated.warp_markers[0],
        translated.warp_markers[1],
        translated.warp_markers[2].model_copy(update={"target_seconds": 3.2}),
    ]
    pinned_clip, _ = update_clip_warp_markers(project, translated, pinned, tmp_path / "uploads")
    dragged_again = [
        pinned_clip.warp_markers[0],
        pinned_clip.warp_markers[1].model_copy(update={"target_seconds": 1.4}),
        pinned_clip.warp_markers[2],
    ]
    explicit, _ = update_clip_warp_markers(project, pinned_clip, dragged_again, tmp_path / "uploads")
    assert explicit.warp_markers[-1].target_seconds == pytest.approx(3.2)
    assert project.tick_duration_seconds(explicit.start_ticks, explicit.duration_ticks) == pytest.approx(3.2)


def test_sync_to_project_aligns_downbeats_and_translates_tail(tmp_path):
    sr = 24000
    duration_ticks = 3840  # 4s at 120 BPM / 480 PPQ
    samples = np.zeros((sr * 4, 2), dtype=np.float32)
    for at in (1.1, 3.1):
        center = int(at * sr)
        samples[center : center + 48] = 0.7 * np.sin(2 * np.pi * 850 * np.arange(48) / sr)[:, None]
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=duration_ticks)
    clip.start_ticks = 960  # clip begins at 1s; project 4/4 bars are at 0s/2s/4s/6s
    clip.downbeat_times = [1.1, 3.1]
    updated, output = sync_clip_warp_to_project(project, clip, tmp_path / "uploads")
    assert output is not None and output.exists()
    assert updated.warp_active is True
    targets = [(item.source_seconds, item.target_seconds) for item in updated.warp_markers]
    assert targets[0] == (0.0, 0.0)
    assert targets[-1] == (4.0, pytest.approx(3.9))
    assert targets[1][0] == pytest.approx(1.1)
    assert targets[1][1] == pytest.approx(1.0, abs=0.002)
    assert targets[2][0] == pytest.approx(3.1)
    assert targets[2][1] == pytest.approx(3.0, abs=0.002)
    processed, _ = read_audio(output)
    assert len(processed) == int(round(sr * 3.9))
    assert project.tick_duration_seconds(updated.start_ticks, updated.duration_ticks) == pytest.approx(3.9)


def test_sync_to_project_rejects_missing_downbeats(tmp_path):
    sr = 24000
    project, clip = clip_project(tmp_path, np.ones((sr, 2), dtype=np.float32) * 0.1, sr=sr, duration_ticks=960)
    with pytest.raises(ValueError, match="Analyze BPM"):
        sync_clip_warp_to_project(project, clip, tmp_path / "uploads")


def test_warp_marker_validation_rejects_crossing_and_unpinned_bounds(tmp_path):
    sr = 24000
    project, clip = clip_project(tmp_path, np.ones((sr, 2), dtype=np.float32) * 0.1, sr=sr, duration_ticks=960)
    with pytest.raises(ValueError, match="first warp marker"):
        update_clip_warp_markers(
            project,
            clip,
            [
                WarpMarker(source_seconds=0.1, target_seconds=0.0),
                WarpMarker(source_seconds=1.0, target_seconds=1.0),
            ],
            tmp_path / "uploads",
        )
    with pytest.raises(ValueError, match="cannot cross"):
        update_clip_warp_markers(
            project,
            clip,
            [
                WarpMarker(source_seconds=0.0, target_seconds=0.0),
                WarpMarker(source_seconds=0.7, target_seconds=0.8),
                WarpMarker(source_seconds=0.6, target_seconds=0.9),
                WarpMarker(source_seconds=1.0, target_seconds=1.0),
            ],
            tmp_path / "uploads",
        )
    with pytest.raises(ValueError, match="warp mode"):
        set_clip_warp_mode(project, clip, "invented", tmp_path / "uploads")


def test_audio_clip_processing_schema_roundtrips(tmp_path):
    sr = 24000
    samples = np.ones((sr // 2, 2), dtype=np.float32) * 0.1
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=480)
    process_audio_clip(project, clip, "normalize", tmp_path / "uploads")
    restored = Project.model_validate_json(project.dump_json())
    assert restored.tracks[0].clips[0].processing_history[0]["operation"] == "normalize"


def test_vocal_midi_conversion_extracts_aligned_notes_without_fake_lyrics(tmp_path, monkeypatch):
    import bdf_studio.importers.audio as audio_importer

    monkeypatch.setattr(audio_importer, "transcribe_lyric_words", lambda path: (_ for _ in ()).throw(RuntimeError("no test asr")))
    sr = 24000
    t = np.arange(sr) / sr
    frequency = np.where(t < 0.5, 220.0, 261.63)
    phase = np.cumsum(frequency) / sr
    samples = (0.35 * np.sin(2 * np.pi * phase))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960)
    clip.start_ticks = 960
    before_tracks = len(project.tracks)
    from bdf_studio.core.audio_editing import vocal_midi_track_from_clip

    track, provenance = vocal_midi_track_from_clip(project, clip)
    assert len(project.tracks) == before_tracks + 1
    assert track.type == "vocal"
    assert len(track.notes) >= 1
    assert min(note.start_ticks for note in track.notes) >= 960
    assert all(note.lyric == "" for note in track.notes)
    assert provenance["lyric_error"] == "no test asr"
    assert provenance["note_count"] == len(track.notes)
    assert project.metadata["vocal_midi_conversions"][-1]["track_id"] == track.id


def test_vocal_midi_conversion_aligns_project_time_words(tmp_path, monkeypatch):
    import bdf_studio.importers.audio as audio_importer

    monkeypatch.setattr(audio_importer, "transcribe_lyric_words", lambda path: ([{"text": "ah", "start": 0.0, "end": 0.9}], "en"))
    sr = 24000
    t = np.arange(sr) / sr
    samples = (0.35 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960)
    clip.start_ticks = 480
    from bdf_studio.core.audio_editing import vocal_midi_track_from_clip

    track, provenance = vocal_midi_track_from_clip(project, clip)
    assert provenance["assigned_word_count"] == 1
    assert any(note.lyric for note in track.notes)
    assert min(note.start_ticks for note in track.notes) >= 480


def test_vocal_midi_conversion_prefers_corrected_clip_words_without_second_asr(tmp_path, monkeypatch):
    import bdf_studio.importers.audio as audio_importer

    def fail_asr(path):
        raise AssertionError("corrected clip words must not trigger a second ASR transcription")

    monkeypatch.setattr(audio_importer, "transcribe_lyric_words", fail_asr)
    sr = 24000
    t = np.arange(sr) / sr
    samples = (0.35 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960)
    clip.start_ticks = 480
    clip.transcribed_lyrics = [TimedLyric(text="corrected", start=0.08, end=0.82)]
    from bdf_studio.core.audio_editing import vocal_midi_track_from_clip

    track, provenance = vocal_midi_track_from_clip(project, clip)
    assert provenance["lyric_source"] == "corrected_clip_words"
    assert provenance["corrected_clip_word_count"] == 1
    assert provenance["corrected_visible_word_count"] == 1
    assert provenance["assigned_word_count"] == 1
    assert provenance["lyric_error"] is None
    assert any(note.lyric == "corrected" for note in track.notes)
    assert all(not note.phonemes for note in track.notes)  # render-time phonemes regenerate from corrected lyrics


def test_vocal_midi_conversion_shifts_corrected_words_into_visible_crop(tmp_path, monkeypatch):
    import bdf_studio.importers.audio as audio_importer

    monkeypatch.setattr(audio_importer, "transcribe_lyric_words", lambda path: (_ for _ in ()).throw(AssertionError("second ASR must not run")))
    sr = 24000
    t = np.arange(sr) / sr
    samples = (0.35 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960, offset_ticks=240)
    clip.transcribed_lyrics = [TimedLyric(text="cropped", start=0.28, end=0.72)]
    from bdf_studio.core.audio_editing import vocal_midi_track_from_clip

    track, provenance = vocal_midi_track_from_clip(project, clip)
    assert provenance["lyric_source"] == "corrected_clip_words"
    assert provenance["assigned_word_count"] == 1
    assert any(note.lyric == "cropped" for note in track.notes)


def test_vocal_midi_conversion_falls_back_to_asr_when_corrected_words_are_outside_crop(tmp_path, monkeypatch):
    import bdf_studio.importers.audio as audio_importer

    monkeypatch.setattr(audio_importer, "transcribe_lyric_words", lambda path: ([{"text": "fresh", "start": 0.0, "end": 0.4}], "en"))
    sr = 24000
    t = np.arange(sr) / sr
    samples = (0.35 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960, offset_ticks=240)
    clip.transcribed_lyrics = [TimedLyric(text="outside", start=0.0, end=0.1)]
    from bdf_studio.core.audio_editing import vocal_midi_track_from_clip

    track, provenance = vocal_midi_track_from_clip(project, clip)
    assert provenance["lyric_source"] == "fresh_asr"
    assert provenance["corrected_visible_word_count"] == 0
    assert any(note.lyric == "fresh" for note in track.notes)


def test_asr_lyrics_reject_low_confidence_non_speech_hypotheses(monkeypatch, tmp_path):
    from types import SimpleNamespace

    import bdf_studio.importers.audio as audio_importer

    audio_path = tmp_path / "tone.wav"
    import soundfile as sf

    sf.write(str(audio_path), np.zeros((8000, 1), dtype=np.float32), 8000)

    low_segment = SimpleNamespace(
        no_speech_prob=0.75,
        avg_logprob=-0.92,
        words=[SimpleNamespace(word=" You", start=0.0, end=0.5, probability=0.03)],
    )

    class LowModel:
        def transcribe(self, *args, **kwargs):
            return iter([low_segment]), SimpleNamespace(language="en")

    monkeypatch.setenv("BDF_STUDIO_WHISPER_SUBPROCESS", "0")
    monkeypatch.setattr(audio_importer, "_whisper_model", lambda *args: LowModel())
    try:
        audio_importer.transcribe_lyric_words(audio_path)
        raise AssertionError("low-confidence non-speech lyrics should be rejected")
    except RuntimeError as exc:
        assert "low-confidence" in str(exc)

    high_segment = SimpleNamespace(
        no_speech_prob=0.2,
        avg_logprob=-0.2,
        words=[SimpleNamespace(word=" hello", start=0.0, end=0.5, probability=0.8)],
    )

    class HighModel:
        def transcribe(self, *args, **kwargs):
            return iter([high_segment]), SimpleNamespace(language="en")

    monkeypatch.setattr(audio_importer, "_whisper_model", lambda *args: HighModel())
    words, language = audio_importer.transcribe_lyric_words(audio_path)
    assert language == "en"
    assert words[0]["text"] == "hello"
    assert words[0]["probability"] == 0.8


def test_asr_lyrics_keep_confident_singing_despite_high_non_speech_probability(monkeypatch, tmp_path):
    from types import SimpleNamespace

    import bdf_studio.importers.audio as audio_importer

    audio_path = tmp_path / "singing.wav"
    sf.write(str(audio_path), np.zeros((8000, 1), dtype=np.float32), 8000)
    singing_segment = SimpleNamespace(
        no_speech_prob=0.866,
        avg_logprob=-0.4,
        words=[SimpleNamespace(word=" 夜", start=2.2, end=2.8, probability=0.9)],
    )

    class SingingModel:
        def transcribe(self, *args, **kwargs):
            return iter([singing_segment]), SimpleNamespace(language="zh")

    monkeypatch.setenv("BDF_STUDIO_WHISPER_SUBPROCESS", "0")
    monkeypatch.setattr(audio_importer, "_whisper_model", lambda *args: SingingModel())
    words, language = audio_importer.transcribe_lyric_words(audio_path)

    assert language == "zh"
    assert [word["text"] for word in words] == ["夜"]
    assert words[0]["no_speech_probability"] == 0.866


def test_asr_cuda_transcription_uses_short_lived_subprocess(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    import bdf_studio.importers.audio as audio_importer

    audio_path = tmp_path / "voice.wav"
    sf.write(str(audio_path), np.zeros((8000, 1), dtype=np.float32), 8000)
    monkeypatch.setattr(audio_importer, "_whisper_cuda_would_be_used", lambda device: True)
    monkeypatch.delenv("BDF_STUDIO_WHISPER_SUBPROCESS", raising=False)
    monkeypatch.delenv("BDF_STUDIO_WHISPER_SUBPROCESS", raising=False)

    def fail_in_process(*args, **kwargs):
        raise AssertionError("CUDA transcription must not run in the API process")

    monkeypatch.setattr(audio_importer, "_transcribe_lyric_words_in_process", fail_in_process)
    run_calls = []

    def fake_run(cmd, **kwargs):
        run_calls.append((cmd, kwargs))
        output = Path(cmd[cmd.index("--output") + 1])
        output.write_text(json.dumps({"words": [{"text": "啦", "start": 0.0, "end": 0.4}], "language": "zh"}), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(audio_importer.subprocess, "run", fake_run)

    words, language = audio_importer.transcribe_lyric_words(audio_path)

    assert language == "zh"
    assert words[0]["text"] == "啦"
    cmd, kwargs = run_calls[0]
    assert cmd[1:3] == ["-m", "bdf_studio.importers.audio"]
    assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"


def test_asr_subprocess_error_surfaces_worker_detail(monkeypatch, tmp_path):
    from types import SimpleNamespace

    import bdf_studio.importers.audio as audio_importer

    audio_path = tmp_path / "voice.wav"
    sf.write(str(audio_path), np.zeros((8000, 1), dtype=np.float32), 8000)
    monkeypatch.setattr(audio_importer, "_whisper_cuda_would_be_used", lambda device: True)
    monkeypatch.setattr(
        audio_importer.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=2, stdout="", stderr="worker boom"),
    )

    with pytest.raises(RuntimeError, match="worker boom"):
        audio_importer.transcribe_lyric_words(audio_path)


def test_manual_clip_bpm_validation_and_clear(tmp_path):
    sr = 24000
    samples = np.zeros((sr // 2, 2), dtype=np.float32)
    project, clip = clip_project(tmp_path, samples, sr=sr)
    from bdf_studio.core.audio_editing import set_clip_analyzed_bpm

    set_clip_analyzed_bpm(clip, 123.456)
    assert clip.analyzed_bpm == 123.456
    for invalid in (0.0, 29.999, 300.001, float("nan"), float("inf")):
        try:
            set_clip_analyzed_bpm(clip, invalid)
            raise AssertionError(f"invalid BPM accepted: {invalid}")
        except ValueError as exc:
            assert "30 and 300" in str(exc)
    assert clip.analyzed_bpm == 123.456
    set_clip_analyzed_bpm(clip, None)
    assert clip.analyzed_bpm is None


def test_short_clip_placement_analysis_keeps_beats_but_not_reference_bpm(tmp_path):
    sr = 24000
    seconds = 4
    samples = np.zeros((sr * seconds, 2), dtype=np.float32)
    for index in range(8):
        start = int(index * 0.5 * sr)
        length = int(0.03 * sr)
        t = np.arange(length) / sr
        amp = 0.7 if index % 4 == 0 else 0.3
        samples[start : start + length, 0] = amp * np.sin(2 * np.pi * 1600 * t) * np.exp(-t * 90)
        samples[start : start + length, 1] = samples[start : start + length, 0]
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960 * seconds)
    from bdf_studio.core.audio_editing import auto_analyze_clip_on_placement

    auto_analyze_clip_on_placement(project, clip)
    assert clip.analyzed_bpm is None
    assert len(clip.beat_times or []) >= 4
    assert len(clip.downbeat_times or []) >= 1


def test_long_media_placement_auto_analyzes_bpm_threshold(tmp_path, monkeypatch):
    import bdf_studio.core.media_library as media_library
    from bdf_studio.core.project_store import ProjectStore

    calls = []

    def fake_auto(project_arg, clip):
        if clip.duration_ticks >= 57600:
            calls.append(clip.duration_ticks)
            clip.analyzed_bpm = 120.0

    monkeypatch.setattr(media_library, "auto_analyze_long_clip_tempo", fake_auto)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    sr = 8000
    sf.write(uploads / "long.wav", np.zeros(sr * 60, dtype=np.float32), sr)
    sf.write(uploads / "short.wav", np.zeros(sr * 59, dtype=np.float32), sr)
    store = ProjectStore(tmp_path / "projects")
    project = store.create("auto bpm")
    _, long_clip = media_library.place_media_clip(store, project, uploads, "long.wav", 0)
    assert long_clip.analyzed_bpm == 120.0
    _, short_clip = media_library.place_media_clip(store, project, uploads, "short.wav", 0)
    assert short_clip.analyzed_bpm is None
    assert calls == [57600]


def test_formant_shift_moves_spectral_envelope_without_pitch_or_duration_change(tmp_path):
    sr = 24000
    t = np.arange(sr) / sr
    f0 = 220.0
    samples = np.zeros_like(t)
    for harmonic in range(1, 18):
        frequency = f0 * harmonic
        amplitude = np.exp(-(((frequency - 900.0) / 420.0) ** 2)) + 0.02
        samples += amplitude * np.sin(2 * np.pi * frequency * t)
    samples = (0.2 * samples / np.max(np.abs(samples)))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960)
    original_path = Path(clip.path)
    from bdf_studio.core.audio_editing import process_audio_clip

    updated, output, _ = process_audio_clip(project, clip, "formant_shift", tmp_path / "out", formant_semitones=4.0)
    assert output and output.exists() and output != original_path
    assert updated.processing_history[-1]["operation"] == "formant_shift"
    assert updated.processing_history[-1]["pitch"] == "preserved"
    data, out_sr = sf.read(output, always_2d=True)
    assert out_sr == sr and len(data) == len(samples)

    def centroid(x):
        spectrum = np.abs(np.fft.rfft(x[:, 0] * np.hanning(len(x))))
        freqs = np.fft.rfftfreq(len(x), 1 / sr)
        return float(np.sum(freqs * spectrum) / np.sum(spectrum))

    assert centroid(data) > centroid(samples) * 1.08

    def pitch_lag(x):
        mono = x[:, 0] - np.mean(x[:, 0])
        corr = np.correlate(mono, mono, mode="full")[len(mono) - 1 :]
        lo, hi = int(sr / 300), int(sr / 150)
        return sr / (lo + int(np.argmax(corr[lo:hi])))

    assert abs(pitch_lag(data) - pitch_lag(samples)) < 1.0
    for invalid in (0.0, 12.5, float("nan")):
        try:
            process_audio_clip(project, clip, "formant_shift", tmp_path / "out", formant_semitones=invalid)
            raise AssertionError("invalid formant shift accepted")
        except ValueError:
            pass


def test_tempo_analysis_persists_real_beat_and_accented_downbeat_times(tmp_path):
    sr = 24000
    seconds = 8
    samples = np.zeros((sr * seconds, 2), dtype=np.float32)
    beat = 0.5
    for index in range(int(seconds / beat)):
        start = int(index * beat * sr)
        length = int(0.035 * sr)
        amp = 0.7 if index % 4 == 0 else 0.25
        t = np.arange(length) / sr
        samples[start : start + length, 0] = amp * np.sin(2 * np.pi * 1800 * t) * np.exp(-t * 90)
        samples[start : start + length, 1] = samples[start : start + length, 0]
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=960 * 8)
    from bdf_studio.core.audio_editing import analyze_clip_tempo

    bpm = analyze_clip_tempo(project, clip)
    assert abs(bpm - 120) < 8
    assert len(clip.beat_times) >= 10
    assert len(clip.downbeat_times) >= 2

    def peak_near(time):
        center = int(time * sr)
        window = samples[max(0, center - 300) : center + 300, 0]
        return float(np.max(np.abs(window))) if len(window) else 0.0

    downbeat_peaks = [peak_near(time) for time in clip.downbeat_times]
    beat_peaks = [peak_near(time) for time in clip.beat_times]
    assert np.mean(downbeat_peaks) > np.mean(beat_peaks) * 1.2
    spacings = np.diff(clip.downbeat_times)
    assert np.all(np.abs(spacings - 2.0) < 0.2)


def test_tempo_change_retargets_warp_markers_musically_and_rerenders(tmp_path):
    sr = 24000
    t = np.arange(sr * 4) / sr
    samples = (0.2 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=3840)
    markers = [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=2.0, target_seconds=2.0),
        WarpMarker(source_seconds=4.0, target_seconds=4.0),
    ]
    warped, first_output = update_clip_warp_markers(project, clip, markers, tmp_path / "uploads")
    assert len(read_audio(first_output)[0]) == sr * 4
    assert warped.warp_markers[-1].target_ticks == pytest.approx(3840, abs=2)
    # Simulate a legacy pre-target-ticks project: the tempo transition infers the
    # musical position through the pre-edit tempo before re-rendering.
    for marker in warped.warp_markers:
        marker.target_ticks = None
    before = project.model_copy(deep=True)
    project.bpm = 60.0
    outputs = retarget_warp_markers_for_tempo_change(before, project, tmp_path / "uploads")
    assert len(outputs) == 1
    # The interior marker follows musical time (2s -> 4s at 60 BPM), while the
    # untransformed two-second tail translates behind it without stretching.
    assert warped.warp_markers[-1].target_seconds == pytest.approx(6.0, abs=0.002)
    assert warped.warp_markers[-1].target_ticks == pytest.approx(2880, abs=2)
    assert warped.duration_ticks == pytest.approx(2880, abs=2)
    assert len(read_audio(outputs[0])[0]) == sr * 6


def test_retarget_hook_preserves_marker_edits_when_timing_geometry_is_unchanged(tmp_path):
    sr = 24000
    t = np.arange(sr * 4) / sr
    samples = (0.2 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=3840)
    warped, _ = update_clip_warp_markers(
        project,
        clip,
        [
            WarpMarker(source_seconds=0.0, target_seconds=0.0),
            WarpMarker(source_seconds=2.0, target_seconds=2.0),
            WarpMarker(source_seconds=4.0, target_seconds=4.0),
        ],
        tmp_path / "uploads",
    )
    before = project.model_copy(deep=True)
    edited = project.model_copy(deep=True)
    edited_clip = edited.tracks[0].clips[0]
    edited_clip.warp_markers[1].target_seconds = 2.375
    edited_clip.warp_markers[1].target_ticks = round((edited_clip.warp_markers[1].target_ticks or 1920) + 360, 6)
    outputs = retarget_warp_markers_for_tempo_change(before, edited, tmp_path / "uploads")
    assert outputs == []
    assert edited_clip.warp_markers[1].target_seconds == pytest.approx(2.375)
    assert edited_clip.warp_markers[1].target_ticks == pytest.approx((warped.warp_markers[1].target_ticks or 1920) + 360)


def test_tempo_map_change_retargets_warp_markers_piecewise(tmp_path):
    sr = 24000
    t = np.arange(sr * 3) / sr
    samples = (0.2 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=1920)
    clip.start_ticks = 0
    project.tempo_map = [TempoPoint(ticks=960, bpm=60.0)]
    warped, _ = update_clip_warp_markers(
        project,
        clip,
        [
            WarpMarker(source_seconds=0.0, target_seconds=0.0),
            WarpMarker(source_seconds=3.0, target_seconds=3.0),
        ],
        tmp_path / "uploads",
    )
    assert warped.warp_markers[-1].target_ticks == pytest.approx(1920, abs=2)
    before = project.model_copy(deep=True)
    project.tempo_map = [TempoPoint(ticks=960, bpm=120.0)]
    outputs = retarget_warp_markers_for_tempo_change(before, project, tmp_path / "uploads")
    assert len(outputs) == 1
    assert warped.warp_markers[-1].target_seconds == pytest.approx(2.0, abs=0.002)
    assert warped.warp_markers[-1].target_ticks == pytest.approx(1920, abs=2)
    assert len(read_audio(outputs[0])[0]) == sr * 2


def test_tempo_change_retargets_single_marker_slide_musically(tmp_path):
    sr = 24000
    t = np.arange(sr * 4) / sr
    samples = (0.2 + 0.1 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=3840)
    warped, _ = update_clip_warp_markers(
        project,
        clip,
        [
            WarpMarker(source_seconds=0.0, target_seconds=0.0),
            WarpMarker(source_seconds=4.0, target_seconds=4.0),
        ],
        tmp_path / "uploads",
    )
    warped, _ = slide_clip_warp(project, warped, 1.0, tmp_path / "uploads")
    assert warped.warp_slide_ticks == pytest.approx(960, abs=2)
    before = project.model_copy(deep=True)
    project.bpm = 60.0
    outputs = retarget_warp_markers_for_tempo_change(before, project, tmp_path / "uploads")
    assert len(outputs) == 1
    assert warped.warp_slide_seconds == pytest.approx(2.0, abs=0.002)
    assert warped.warp_slide_ticks == pytest.approx(960, abs=2)
    assert len(read_audio(outputs[0])[0]) == sr * 8


def test_hidden_warp_markers_follow_tempo_when_reenabled(tmp_path):
    sr = 24000
    t = np.arange(sr * 4) / sr
    samples = (0.2 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=3840)
    warped, _ = update_clip_warp_markers(
        project,
        clip,
        [
            WarpMarker(source_seconds=0.0, target_seconds=0.0),
            WarpMarker(source_seconds=2.0, target_seconds=3.0),
            WarpMarker(source_seconds=4.0, target_seconds=4.0),
        ],
        tmp_path / "uploads",
    )
    set_clip_warp_enabled(project, warped, False, tmp_path / "uploads")
    project.bpm = 60.0
    _, output = set_clip_warp_enabled(project, warped, True, tmp_path / "uploads")
    assert output is not None
    assert warped.warp_markers[1].target_ticks == pytest.approx(2880, abs=2)
    assert warped.warp_markers[1].target_seconds == pytest.approx(6.0, abs=0.002)
    assert warped.warp_markers[-1].target_seconds == pytest.approx(8.0, abs=0.002)
    assert len(read_audio(output)[0]) == sr * 8


def test_moving_warped_clip_across_tempo_map_rerenders_musical_targets(tmp_path):
    sr = 24000
    t = np.arange(sr * 3) / sr
    samples = (0.2 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=1920)
    clip.start_ticks = 0
    project.tempo_map = [TempoPoint(ticks=960, bpm=60.0)]
    warped, first_output = update_clip_warp_markers(
        project,
        clip,
        [
            WarpMarker(source_seconds=0.0, target_seconds=0.0),
            WarpMarker(source_seconds=3.0, target_seconds=3.0),
        ],
        tmp_path / "uploads",
    )
    assert warped.warp_markers[-1].target_ticks == pytest.approx(1920, abs=2)
    assert len(read_audio(first_output)[0]) == sr * 3
    before = project.model_copy(deep=True)
    warped.start_ticks = 960
    outputs = retarget_warp_markers_for_tempo_change(before, project, tmp_path / "uploads")
    assert len(outputs) == 1
    assert outputs[0] != first_output
    assert warped.warp_markers[-1].target_ticks == pytest.approx(1920, abs=2)
    assert warped.warp_markers[-1].target_seconds == pytest.approx(4.0, abs=0.002)
    assert len(read_audio(outputs[0])[0]) == sr * 4


def test_moving_warped_clip_at_constant_tempo_does_not_rerender(tmp_path):
    sr = 24000
    t = np.arange(sr * 2) / sr
    samples = (0.2 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, axis=1)
    project, clip = clip_project(tmp_path, samples, sr=sr, duration_ticks=1920)
    clip.start_ticks = 0
    warped, first_output = update_clip_warp_markers(
        project,
        clip,
        [
            WarpMarker(source_seconds=0.0, target_seconds=0.0),
            WarpMarker(source_seconds=2.0, target_seconds=2.0),
        ],
        tmp_path / "uploads",
    )
    before = project.model_copy(deep=True)
    warped.start_ticks = 960
    outputs = retarget_warp_markers_for_tempo_change(before, project, tmp_path / "uploads")
    assert outputs == []
    assert warped.path == str(first_output)
    assert warped.warp_markers[-1].target_seconds == pytest.approx(2.0, abs=0.002)
