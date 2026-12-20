import shutil
import zipfile

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.effects import (
    _REVERB_PRESETS,
    apply_effect_chain,
    apply_room_effect,
    apply_studio_reverb,
    effect_chain_tail_samples,
    reverb_impulse_response,
    room_effect_tail_samples,
    studio_reverb_tail_samples,
)
from bdf_studio.core.models import (
    AudioClip,
    EffectInstance,
    EQ3Band,
    EQ3Settings,
    LimiterSettings,
    MidiClip,
    MidiNote,
    Project,
    ReverbSettings,
    Track,
    TrackType,
)
from bdf_studio.exporters.master import (
    _ffmpeg_loudness_measurement,
    export_master_wav,
    export_stems_zip,
)


def _reference_reverb_impulse(preset: str, sample_rate: int) -> np.ndarray:
    duration, decay, damping = _REVERB_PRESETS[preset]
    length = max(32, int(round(duration * sample_rate)))
    t = np.arange(length, dtype=np.float64) / sample_rate
    seed = {"room": 7101, "hall": 7102, "church": 7103, "cinematic": 7104}[preset]
    rng = np.random.default_rng(seed)
    impulse = rng.standard_normal((length, 2)) * np.exp(-decay * t)[:, None]
    alpha = float(np.clip(damping, 0.05, 0.95))
    for channel in range(2):
        for index in range(1, length):
            impulse[index, channel] = alpha * impulse[index - 1, channel] + (1.0 - alpha) * impulse[index, channel]
    for delay, gain in ((0.011, 0.42), (0.023, 0.28), (0.037, 0.18)):
        pos = int(delay * sample_rate)
        if pos < length:
            impulse[pos] += np.array([gain, gain * 0.82])
    peak = np.max(np.abs(impulse))
    if peak > 0:
        impulse /= peak
    return impulse.astype(np.float32)


def _rms(data: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(data)))) if data.size else 0.0


def test_reverb_impulse_response_vectorized_matches_reference_loop_and_is_copy_safe():
    sr = 24000
    for preset in ("room", "hall", "church", "cinematic"):
        settings = ReverbSettings(preset=preset)
        actual = reverb_impulse_response(settings, sr)
        expected = _reference_reverb_impulse(preset, sr)
        np.testing.assert_allclose(actual, expected, atol=1e-6)
        # Mutating caller buffer must not poison cached IRs.
        snapshot = actual.copy()
        actual.fill(0.0)
        np.testing.assert_allclose(reverb_impulse_response(settings, sr), snapshot, atol=1e-7)


def test_tail_length_helpers_account_for_active_wet_and_room_distance():
    sr = 24000
    eq = EffectInstance(type="eq3", eq3=EQ3Settings(mid=EQ3Band(frequency_hz=1000, gain_db=3.0)))
    hall = EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="hall", wet_percent=35.0))
    room_dry = EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="room", wet_percent=0.0))
    bypassed = EffectInstance(
        type="studio_reverb",
        bypassed=True,
        studio_reverb=ReverbSettings(preset="church", wet_percent=80.0),
    )
    inactive = EffectInstance(
        type="studio_reverb",
        active=False,
        studio_reverb=ReverbSettings(preset="cinematic", wet_percent=80.0),
    )

    assert studio_reverb_tail_samples(eq, sr) == 0
    assert studio_reverb_tail_samples(room_dry, sr) == 0
    assert studio_reverb_tail_samples(bypassed, sr) == 0
    assert studio_reverb_tail_samples(inactive, sr) == 0
    expected_hall = int(round(1.6 * sr)) - 1
    assert studio_reverb_tail_samples(hall, sr) == expected_hall
    assert effect_chain_tail_samples([eq, hall, room_dry, bypassed], sr) == expected_hall

    second = EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="room", wet_percent=20.0))
    assert effect_chain_tail_samples([hall, second], sr) == expected_hall + int(round(0.45 * sr)) - 1

    assert room_effect_tail_samples("church_30", 0.0, "vocal", sr) == 0
    assert room_effect_tail_samples("church_30", 0.8, "audio", sr) == 0
    studio_tail = room_effect_tail_samples("studio_8", 0.8, TrackType.VOCAL, sr)
    church_tail = room_effect_tail_samples("church_30", 0.8, TrackType.VOCAL, sr)
    assert church_tail > studio_tail > int(round(0.45 * sr))


def test_apply_studio_reverb_preserve_tail_and_post_reverb_limiter():
    sr = 24000
    dry_len = sr // 10
    data = np.zeros((dry_len, 2), dtype=np.float32)
    data[0] = 0.8

    reverb = EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="hall", wet_percent=60.0))
    truncated = apply_studio_reverb(data, sr, reverb, preserve_tail=False)
    tailed = apply_studio_reverb(data, sr, reverb, preserve_tail=True)

    assert len(truncated) == dry_len
    assert len(tailed) > dry_len + sr // 2
    np.testing.assert_allclose(tailed[:dry_len], truncated, atol=1e-6)
    assert _rms(tailed[dry_len : dry_len + sr // 4]) > 0.001
    assert float(np.max(np.abs(tailed[-1]))) < 1e-4

    silence = np.zeros((dry_len, 2), dtype=np.float32)
    silent_tailed = apply_studio_reverb(silence, sr, reverb, preserve_tail=True)
    assert len(silent_tailed) == dry_len

    limiter = EffectInstance(
        type="master_limiter",
        master_limiter=LimiterSettings(gain_db=12.0, ceiling_db=-6.0, attack_ms=1.0, release_ms=80.0),
    )
    limited = apply_effect_chain(data, sr, [reverb, limiter], preserve_tail=True)
    assert len(limited) == len(tailed)
    assert float(np.max(np.abs(limited))) <= 10.0 ** (-6.0 / 20.0) + 1e-5
    assert _rms(limited[dry_len : dry_len + sr // 4]) > 0.001


def test_apply_room_effect_preserve_tail_and_zero_distance_transparency():
    sr = 24000
    dry_len = sr // 10
    data = np.zeros((dry_len, 1), dtype=np.float32)
    data[-10, 0] = 0.8

    transparent = apply_room_effect(data, sr, "church_30", -0.7, 0.0, "vocal", preserve_tail=True)
    assert len(transparent) == dry_len

    studio = apply_room_effect(data, sr, "studio_8", -0.6, 0.8, "vocal", preserve_tail=True)
    church = apply_room_effect(data, sr, "church_30", -0.6, 0.8, "vocal", preserve_tail=True)
    assert len(church) > len(studio) > dry_len + sr // 4
    assert _rms(church[dry_len : dry_len + sr // 2]) > 1e-4
    assert float(np.sum(church[:, 0] ** 2)) > float(np.sum(church[:, 1] ** 2)) * 1.5


def test_export_preserves_inter_clip_reverb_carryover_and_end_tail(tmp_path, monkeypatch):
    sr = 24000
    clip1_path = tmp_path / "clip1.wav"
    clip2_path = tmp_path / "clip2.wav"
    t = np.arange(sr // 2) / sr
    tone1 = (0.3 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)
    tone2 = np.zeros(sr // 2, dtype=np.float32)
    tone2[-int(0.05 * sr) :] = (0.4 * np.sin(2 * np.pi * 660.0 * t[: int(0.05 * sr)])).astype(np.float32)
    sf.write(clip1_path, np.column_stack([tone1, tone1]), sr)
    sf.write(clip2_path, np.column_stack([tone2, tone2]), sr)

    def build_project(wet_percent: float) -> Project:
        project = Project(title="Carryover", bpm=120)
        track = project.add_track(Track(name="Lead", type=TrackType.VOCAL, volume=1.0))
        track.clips = [
            AudioClip(path=str(clip1_path), start_ticks=0, duration_ticks=480),
            AudioClip(path=str(clip2_path), start_ticks=960, duration_ticks=480),
        ]
        track.effects.append(
            EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="hall", wet_percent=wet_percent))
        )
        return project

    dry_project = build_project(0.0)
    wet_project = build_project(60.0)

    dry_zip = tmp_path / "dry-stems.zip"
    wet_zip = tmp_path / "wet-stems.zip"
    export_stems_zip(dry_project, dry_zip, sample_rate=sr)
    export_stems_zip(wet_project, wet_zip, sample_rate=sr)

    with zipfile.ZipFile(dry_zip) as archive:
        archive.extractall(tmp_path / "dry-extract")
    with zipfile.ZipFile(wet_zip) as archive:
        archive.extractall(tmp_path / "wet-extract")
        manifest = archive.read("stems_manifest.json").decode("utf-8")
        assert "preserved decay tails" in manifest

    dry_stem, _ = sf.read(tmp_path / "dry-extract" / "01_Lead.wav", always_2d=True)
    wet_stem, _ = sf.read(tmp_path / "wet-extract" / "01_Lead.wav", always_2d=True)

    dry_end = int(1.5 * sr)
    gap_slice = slice(int(0.65 * sr), int(0.95 * sr))
    assert len(dry_stem) == dry_end
    assert _rms(dry_stem[gap_slice]) < 1e-6

    assert len(wet_stem) > dry_end + int(0.9 * sr)
    assert _rms(wet_stem[gap_slice]) > 0.004
    assert _rms(wet_stem[dry_end : dry_end + sr // 4]) > _rms(wet_stem[-sr // 4 :]) > 1e-5
    assert float(np.max(np.abs(wet_stem[-1]))) < 1e-4

    captured: dict[str, np.ndarray] = {}

    def capture(samples, output_path, _sample_rate):
        captured["samples"] = samples.copy()
        return output_path

    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", capture)
    export_master_wav(wet_project, tmp_path / "wet-master.wav", sample_rate=sr)
    master = captured["samples"]
    assert len(master) == len(wet_stem)
    assert _rms(master[gap_slice]) > 0.004
    assert _rms(master[dry_end : dry_end + sr // 4]) > 0.004


def test_export_room_midi_and_master_reverb_tails(tmp_path, monkeypatch):
    sr = 24000
    clip_path = tmp_path / "pulse.wav"
    t = np.arange(sr // 2) / sr
    tone = (0.3 * np.sin(2 * np.pi * 520.0 * t)).astype(np.float32)
    sf.write(clip_path, np.column_stack([tone, tone]), sr)

    dry_samples = sr // 2

    captured: dict[str, np.ndarray] = {}

    def capture(samples, output_path, _sample_rate):
        captured["samples"] = samples.copy()
        return output_path

    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", capture)

    # Case A: Vocal Room Effect tail (no insert effects)
    room_project = Project(title="Room Tail", bpm=120, room_size="church_30")
    vocal = room_project.add_track(
        Track(name="Vocal", type=TrackType.VOCAL, volume=1.0, room_distance=0.8, room_x=-0.5)
    )
    vocal.clips.append(AudioClip(path=str(clip_path), start_ticks=0, duration_ticks=480))
    room_zip = tmp_path / "room-stems.zip"
    export_stems_zip(room_project, room_zip, sample_rate=sr)
    with zipfile.ZipFile(room_zip) as archive:
        archive.extractall(tmp_path / "room-extract")
    room_stem, _ = sf.read(tmp_path / "room-extract" / "01_Vocal.wav", always_2d=True)
    export_master_wav(room_project, tmp_path / "room-master.wav", sample_rate=sr)
    assert len(room_stem) > dry_samples + int(1.0 * sr)
    assert len(captured["samples"]) == len(room_stem)
    assert float(np.sum(room_stem[dry_samples:, 0] ** 2)) > float(np.sum(room_stem[dry_samples:, 1] ** 2))

    # Case B: MIDI track insert reverb tail
    midi_project = Project(title="MIDI Reverb", bpm=120)
    midi_track = midi_project.add_track(Track(name="Keys", type=TrackType.MIDI, volume=1.0))
    midi_track.midi_clips.append(
        MidiClip(start_ticks=0, duration_ticks=480, notes=[MidiNote(pitch=60, start_ticks=0, duration_ticks=240, velocity=100)])
    )
    midi_track.effects.append(
        EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="hall", wet_percent=55.0))
    )
    midi_zip = tmp_path / "midi-stems.zip"
    export_stems_zip(midi_project, midi_zip, sample_rate=sr)
    with zipfile.ZipFile(midi_zip) as archive:
        archive.extractall(tmp_path / "midi-extract")
    midi_stem, _ = sf.read(tmp_path / "midi-extract" / "01_Keys.wav", always_2d=True)
    assert len(midi_stem) > int(1.4 * sr)
    assert _rms(midi_stem[int(0.6 * sr) : int(1.0 * sr)]) > 1e-4

    # Case C: Master bus reverb tail extends master while stem remains exact dry length
    master_project = Project(title="Master Reverb", bpm=120)
    bgm = master_project.add_track(Track(name="BGM", type=TrackType.AUDIO, volume=1.0))
    bgm.clips.append(AudioClip(path=str(clip_path), start_ticks=0, duration_ticks=480))
    master_project.master_effects.append(
        EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="church", wet_percent=50.0))
    )
    master_stems = tmp_path / "master-stems.zip"
    export_stems_zip(master_project, master_stems, sample_rate=sr)
    with zipfile.ZipFile(master_stems) as archive:
        archive.extractall(tmp_path / "master-stems-extract")
    bgm_stem, _ = sf.read(tmp_path / "master-stems-extract" / "01_BGM.wav", always_2d=True)
    export_master_wav(master_project, tmp_path / "master-reverb.wav", sample_rate=sr)
    assert len(bgm_stem) == dry_samples
    assert len(captured["samples"]) > dry_samples + int(1.5 * sr)
    assert _rms(captured["samples"][dry_samples : dry_samples + sr]) > 0.005


def test_dry_and_bypassed_exports_keep_exact_duration(tmp_path, monkeypatch):
    sr = 24000
    clip_path = tmp_path / "dry.wav"
    sf.write(clip_path, np.ones((sr // 2, 2), dtype=np.float32) * 0.2, sr)
    project = Project(title="Exact Dry", bpm=120)
    track = project.add_track(Track(name="Dry", type=TrackType.VOCAL, volume=1.0, room_distance=0.0))
    track.clips.append(AudioClip(path=str(clip_path), start_ticks=0, duration_ticks=480))
    track.effects.append(
        EffectInstance(type="studio_reverb", bypassed=True, studio_reverb=ReverbSettings(preset="cinematic", wet_percent=80.0))
    )
    track.effects.append(
        EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="church", wet_percent=0.0))
    )

    captured: dict[str, np.ndarray] = {}

    def capture(samples, output_path, _sample_rate):
        captured["samples"] = samples.copy()
        return output_path

    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", capture)
    stems_out = tmp_path / "exact-dry.zip"
    export_stems_zip(project, stems_out, sample_rate=sr)
    with zipfile.ZipFile(stems_out) as archive:
        archive.extractall(tmp_path / "exact-dry-extract")
    stem, _ = sf.read(tmp_path / "exact-dry-extract" / "01_Dry.wav", always_2d=True)
    export_master_wav(project, tmp_path / "exact-dry-master.wav", sample_rate=sr)
    assert len(stem) == sr // 2
    assert len(captured["samples"]) == sr // 2


def test_range_export_captures_incoming_reverb_bleed_with_exact_bounds(tmp_path, monkeypatch):
    sr = 24000
    clip_path = tmp_path / "pre_clip.wav"
    t = np.arange(sr // 2) / sr
    tone = (0.3 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)
    sf.write(clip_path, np.column_stack([tone, tone]), sr)

    project = Project(title="Range Tail Bleed", bpm=120)
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL, volume=1.0))
    track.clips.append(AudioClip(path=str(clip_path), start_ticks=0, duration_ticks=480))
    track.effects.append(
        EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="hall", wet_percent=80.0))
    )

    captured: dict[str, np.ndarray] = {}

    def capture(samples, output_path, _sample_rate):
        captured["samples"] = samples.copy()
        return output_path

    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", capture)
    export_master_wav(project, tmp_path / "range-master.wav", sample_rate=sr, start_ticks=480, end_ticks=960)
    ranged_master = captured["samples"]
    assert len(ranged_master) == sr // 2
    assert _rms(ranged_master[: sr // 4]) > _rms(ranged_master[sr // 4 :]) > 0.002

    stems_out = tmp_path / "range-stems.zip"
    export_stems_zip(project, stems_out, sample_rate=sr, start_ticks=480, end_ticks=960)
    with zipfile.ZipFile(stems_out) as archive:
        archive.extractall(tmp_path / "range-extract")
    ranged_stem, _ = sf.read(tmp_path / "range-extract" / "01_Lead.wav", always_2d=True)
    assert len(ranged_stem) == sr // 2
    assert _rms(ranged_stem[: sr // 4]) > _rms(ranged_stem[sr // 4 :]) > 0.002


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required for loudnorm integration test")
def test_real_ffmpeg_loudnorm_master_export_with_reverb_and_room_tail(tmp_path):
    sr = 48000
    clip_path = tmp_path / "phrase.wav"
    t = np.arange(int(1.5 * sr)) / sr
    envelope = np.sin(np.pi * np.arange(len(t)) / len(t))
    tone = (0.25 * envelope * np.sin(2 * np.pi * 330.0 * t)).astype(np.float32)
    sf.write(clip_path, np.column_stack([tone, tone]), sr)

    project = Project(title="Loudnorm Tail", bpm=120, room_size="choir_16")
    vocal = project.add_track(
        Track(name="Lead", type=TrackType.VOCAL, volume=1.0, room_distance=0.55, room_x=0.25)
    )
    vocal.clips.append(AudioClip(path=str(clip_path), start_ticks=0, duration_ticks=1440))
    vocal.effects.append(
        EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="hall", wet_percent=35.0))
    )

    output = tmp_path / "master-loudnorm-tail.wav"
    export_master_wav(project, output, sample_rate=sr)
    assert output.exists()
    master, master_sr = sf.read(output, always_2d=True)
    assert master_sr == sr
    assert np.isfinite(master).all()
    dry_samples = int(1.5 * sr)
    assert len(master) > dry_samples + int(0.8 * sr)
    early_tail_rms = _rms(master[dry_samples : dry_samples + sr // 2])
    mid_tail_rms = _rms(master[dry_samples + sr // 2 : dry_samples + sr])
    end_tail_rms = _rms(master[-sr // 4 :])
    assert early_tail_rms > 1e-3
    assert early_tail_rms > mid_tail_rms > 1e-4
    assert mid_tail_rms > end_tail_rms > 1e-6
    assert float(np.max(np.abs(master[-1]))) < 1e-4
    measurement = _ffmpeg_loudness_measurement(output)
    assert abs(measurement["input_i"] - (-14.0)) <= 0.3
    assert measurement["input_tp"] < -1.0


def test_reverb_and_room_preserve_unity_mix_balance(tmp_path, monkeypatch):
    sr = 48000
    t = np.arange(sr) / sr
    rng = np.random.default_rng(42)
    broadband = (
        0.12 * np.sin(2 * np.pi * 220.0 * t)
        + 0.08 * np.sin(2 * np.pi * 550.0 * t)
        + 0.05 * np.sin(2 * np.pi * 1100.0 * t)
        + 0.03 * rng.standard_normal(len(t))
    ).astype(np.float32)
    stereo = np.column_stack([broadband, broadband])
    in_rms = _rms(stereo)

    for preset in ("room", "hall", "church", "cinematic"):
        effect = EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset=preset, wet_percent=100.0))
        wet = apply_studio_reverb(stereo, sr, effect, preserve_tail=True)
        wet_rms = _rms(wet[:sr])
        ratio = wet_rms / in_rms
        assert 0.5 <= ratio <= 2.0, f"{preset} wet gain out of bounds: {ratio:.3f}x"

    roomed = apply_room_effect(stereo, sr, "church_30", 0.28, 0.64, "vocal", preserve_tail=True)
    room_ratio = _rms(roomed[:sr]) / in_rms
    assert 0.35 <= room_ratio <= 0.75

    vocal_path = tmp_path / "vocal.wav"
    bgm_path = tmp_path / "bgm.wav"
    bgm_wave = (0.12 * np.sin(2 * np.pi * 110.0 * t) + 0.08 * np.sin(2 * np.pi * 330.0 * t)).astype(np.float32)
    sf.write(vocal_path, stereo, sr)
    sf.write(bgm_path, np.column_stack([bgm_wave, bgm_wave]), sr)

    project = Project(title="Balanced Mix", bpm=120, room_size="church_30")
    vocal = project.add_track(
        Track(name="Lead", type=TrackType.VOCAL, volume=0.9, room_x=0.28, room_distance=0.64)
    )
    vocal.clips.append(AudioClip(path=str(vocal_path), start_ticks=0, duration_ticks=960))
    vocal.effects.append(
        EffectInstance(type="studio_reverb", studio_reverb=ReverbSettings(preset="hall", wet_percent=23.0))
    )
    bgm = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT, volume=0.8))
    bgm.clips.append(AudioClip(path=str(bgm_path), start_ticks=0, duration_ticks=960))

    stems_out = tmp_path / "balanced-stems.zip"
    export_stems_zip(project, stems_out, sample_rate=sr)
    with zipfile.ZipFile(stems_out) as archive:
        archive.extractall(tmp_path / "balanced-extract")
    vocal_stem, _ = sf.read(tmp_path / "balanced-extract" / "01_Lead.wav", always_2d=True)
    bgm_stem, _ = sf.read(tmp_path / "balanced-extract" / "02_BGM.wav", always_2d=True)
    vocal_bgm_ratio = _rms(vocal_stem[:sr]) / _rms(bgm_stem[:sr])
    assert 0.15 <= vocal_bgm_ratio <= 1.5

    captured: dict[str, np.ndarray] = {}

    def capture(samples, output_path, _sample_rate):
        captured["samples"] = samples.copy()
        return output_path

    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", capture)
    export_master_wav(project, tmp_path / "balanced-master.wav", sample_rate=sr)
    assert _rms(captured["samples"][:sr]) >= _rms(bgm_stem[:sr]) * 0.85
