import zipfile

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.effects import apply_effect_chain
from bdf_studio.core.models import (
    AudioClip,
    CompressorSettings,
    DeEsserSettings,
    EffectInstance,
    EQ3Band,
    EQ3Settings,
    LimiterSettings,
    Project,
    ReverbSettings,
    Track,
    TrackType,
)
from bdf_studio.exporters.master import export_master_wav, export_stems_zip


def sine(path, frequency, sr=24000, seconds=1.0, amplitude=0.1):
    t = np.arange(int(sr * seconds)) / sr
    data = (np.sin(2 * np.pi * frequency * t) * amplitude).astype(np.float32)
    sf.write(path, np.column_stack([data, data]), sr)


def test_eq3_mid_peaking_has_quantitative_center_boost_and_bypass_semantics():
    sr = 24000
    t = np.arange(sr) / sr
    data = (np.sin(2 * np.pi * 1000 * t) * 0.1).astype(np.float32)[:, None]
    effect = EffectInstance(eq3=EQ3Settings(mid=EQ3Band(frequency_hz=1000, gain_db=12.0, q=1.0)))
    processed = apply_effect_chain(data, sr, [effect])
    steady = slice(sr // 10, sr)
    ratio = float(np.sqrt(np.mean(processed[steady] ** 2)) / np.sqrt(np.mean(data[steady] ** 2)))
    assert ratio == pytest.approx(3.981, rel=0.025)

    effect.bypassed = True
    bypassed = apply_effect_chain(data, sr, [effect])
    assert np.allclose(bypassed, data, atol=1e-6)
    effect.bypassed = False
    effect.active = False
    deactivated = apply_effect_chain(data, sr, [effect])
    assert np.allclose(deactivated, data, atol=1e-6)


def test_eq3_shelves_shape_low_and_high_frequency_energy():
    sr = 24000
    t = np.arange(sr) / sr
    low_tone = (np.sin(2 * np.pi * 100 * t) * 0.1).astype(np.float32)[:, None]
    high_tone = (np.sin(2 * np.pi * 8000 * t) * 0.1).astype(np.float32)[:, None]
    effect = EffectInstance(eq3=EQ3Settings(
        low=EQ3Band(frequency_hz=200, gain_db=12.0),
        high=EQ3Band(frequency_hz=6000, gain_db=-12.0),
    ))
    low_processed = apply_effect_chain(low_tone, sr, [effect])
    high_processed = apply_effect_chain(high_tone, sr, [effect])
    steady = slice(sr // 4, sr)
    low_ratio = float(np.sqrt(np.mean(low_processed[steady] ** 2)) / np.sqrt(np.mean(low_tone[steady] ** 2)))
    high_ratio = float(np.sqrt(np.mean(high_processed[steady] ** 2)) / np.sqrt(np.mean(high_tone[steady] ** 2)))
    assert low_ratio > 2.5
    assert high_ratio < 0.35


def test_eq3_band_validation_is_bounded():
    with pytest.raises(ValueError, match="20–20000"):
        EQ3Band(frequency_hz=10)
    with pytest.raises(ValueError, match="±24"):
        EQ3Band(frequency_hz=1000, gain_db=25)
    with pytest.raises(ValueError, match="0.1–18"):
        EQ3Band(frequency_hz=1000, q=20)


def test_track_eq3_is_exported_in_stems_and_master_eq_in_master_only(tmp_path, monkeypatch):
    sr = 24000
    source = tmp_path / "tone.wav"
    sine(source, 1000, sr)
    project = Project(title="FX", bpm=120)
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL, volume=1.0))
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    track.effects.append(EffectInstance(eq3=EQ3Settings(mid=EQ3Band(frequency_hz=1000, gain_db=12.0, q=1.0))))

    output = tmp_path / "fx-stems.zip"
    export_stems_zip(project, output, sample_rate=sr)
    extract = tmp_path / "fx-extract"
    with zipfile.ZipFile(output) as archive:
        archive.extractall(extract)
    stem, stem_sr = sf.read(extract / "01_Lead.wav", always_2d=True)
    assert stem_sr == sr
    steady = slice(sr // 10, sr)
    assert float(np.sqrt(np.mean(stem[steady] ** 2))) == pytest.approx(0.1 / np.sqrt(2) * 3.981, rel=0.04)

    captured = {}
    def capture(samples, output_path, sample_rate):
        captured["samples"] = samples.copy()
        return output_path
    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", capture)
    export_master_wav(project, tmp_path / "fx-master.wav", sample_rate=sr)
    mastered = captured["samples"]
    assert float(np.sqrt(np.mean(mastered[steady] ** 2))) == pytest.approx(0.1 / np.sqrt(2) * 3.981, rel=0.04)

    project.master_effects.append(EffectInstance(eq3=EQ3Settings(mid=EQ3Band(frequency_hz=1000, gain_db=-12.0, q=1.0))))
    captured.clear()
    export_master_wav(project, tmp_path / "fx-master-cut.wav", sample_rate=sr)
    mastered_cut = captured["samples"]
    # +12dB track EQ followed by -12dB master EQ approximately restores the original steady-state level.
    assert float(np.sqrt(np.mean(mastered_cut[steady] ** 2))) == pytest.approx(0.1 / np.sqrt(2), rel=0.08)


def test_little_compressor_reduces_sustained_peak_and_honors_bypass():
    sr = 48000
    t = np.arange(sr) / sr
    data = (np.sin(2 * np.pi * 1000 * t) * 0.5).astype(np.float32)[:, None]
    effect = EffectInstance(type="little_compressor", little_compressor=CompressorSettings(
        threshold_db=-24.0,
        ratio=4.0,
        attack_ms=1.0,
        release_ms=100.0,
        makeup_db=0.0,
        knee_db=0.0,
    ))
    processed = apply_effect_chain(data, sr, [effect])
    steady_in = np.max(np.abs(data[-4800:]))
    steady_out = np.max(np.abs(processed[-4800:]))
    reduction_db = 20 * np.log10(steady_in / steady_out)
    assert reduction_db == pytest.approx(13.5, abs=0.8)

    effect.little_compressor.makeup_db = 6.0
    louder = apply_effect_chain(data, sr, [effect])
    assert np.max(np.abs(louder[-4800:])) > steady_out * 1.8
    effect.bypassed = True
    assert np.allclose(apply_effect_chain(data, sr, [effect]), data, atol=1e-6)


def test_little_compressor_validation_and_edit_patch():
    with pytest.raises(ValueError, match="threshold"):
        CompressorSettings(threshold_db=-61)
    with pytest.raises(ValueError, match="ratio"):
        CompressorSettings(ratio=0.5)
    with pytest.raises(ValueError, match="attack"):
        CompressorSettings(attack_ms=0.01)
    with pytest.raises(ValueError, match="release"):
        CompressorSettings(release_ms=5)
    with pytest.raises(ValueError, match="makeup"):
        CompressorSettings(makeup_db=25)

    from bdf_studio.core.editing import add_effect, update_effect
    project = Project(title="Comp")
    track = project.add_track(Track(name="Comp", type=TrackType.VOCAL))
    effect = add_effect(project, "little_compressor", track.id)
    updated = update_effect(project, effect.id, {"compressor": {"threshold_db": -30, "ratio": 6, "attack_ms": 4, "release_ms": 90, "makeup_db": 3}}, track.id)
    assert updated.little_compressor.threshold_db == -30
    assert updated.little_compressor.ratio == 6
    with pytest.raises(ValueError, match="unsupported compressor"):
        update_effect(project, effect.id, {"compressor": {"sidechain": "bad"}}, track.id)
    with pytest.raises(ValueError, match="unsupported compressor"):
        update_effect(project, effect.id, {"compressor": {"knee_db": 3}}, track.id)


def test_little_compressor_is_exported_in_stems_and_master_insert_chain(tmp_path, monkeypatch):
    sr = 48000
    source = tmp_path / "loud-tone.wav"
    sine(source, 1000, sr, seconds=1.0, amplitude=0.5)
    project = Project(title="Comp export", bpm=120)
    track = project.add_track(Track(name="Comp", type=TrackType.VOCAL, volume=1.0))
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    track.effects.append(EffectInstance(type="little_compressor", little_compressor=CompressorSettings(
        threshold_db=-24.0, ratio=4.0, attack_ms=1.0, release_ms=100.0, makeup_db=0.0, knee_db=0.0
    )))

    output = tmp_path / "comp-stems.zip"
    export_stems_zip(project, output, sample_rate=sr)
    extract = tmp_path / "comp-extract"
    with zipfile.ZipFile(output) as archive:
        archive.extractall(extract)
    stem, _ = sf.read(extract / "01_Comp.wav", always_2d=True)
    steady_in = 0.5
    steady_out = float(np.max(np.abs(stem[-4800:])))
    assert 20 * np.log10(steady_in / steady_out) == pytest.approx(13.5, abs=1.0)

    captured = {}
    def capture(samples, output_path, sample_rate):
        captured["samples"] = samples.copy()
        return output_path
    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", capture)
    export_master_wav(project, tmp_path / "comp-master.wav", sample_rate=sr)
    mastered_peak = float(np.max(np.abs(captured["samples"][-4800:])))
    assert mastered_peak < steady_in * 0.35


def test_little_reverb_convolution_tail_wet_mix_and_validation():
    sr = 48000
    impulse = np.zeros((sr // 10, 2), dtype=np.float32)
    impulse[0] = 1.0
    effect = EffectInstance(type="little_reverb", little_reverb=ReverbSettings(preset="hall", wet_percent=100.0))
    wet = apply_effect_chain(impulse, sr, [effect])
    assert wet.shape == impulse.shape
    assert np.max(np.abs(wet[100:])) > 0.01
    assert not np.allclose(wet, impulse)

    effect.little_reverb.wet_percent = 0.0
    assert np.allclose(apply_effect_chain(impulse, sr, [effect]), impulse, atol=1e-6)
    effect.bypassed = True
    effect.little_reverb.wet_percent = 100.0
    assert np.allclose(apply_effect_chain(impulse, sr, [effect]), impulse, atol=1e-6)

    with pytest.raises(ValueError, match="0–100"):
        ReverbSettings(wet_percent=101)
    with pytest.raises(ValueError, match="preset"):
        ReverbSettings(preset="garage")

    from bdf_studio.core.editing import add_effect, update_effect
    project = Project(title="Reverb")
    track = project.add_track(Track(name="Space", type=TrackType.VOCAL))
    created = add_effect(project, "little_reverb", track.id)
    updated = update_effect(project, created.id, {"reverb": {"preset": "cinematic", "wet_percent": 35}}, track.id)
    assert updated.little_reverb.preset == "cinematic"
    assert updated.little_reverb.wet_percent == 35
    with pytest.raises(ValueError, match="unsupported reverb"):
        update_effect(project, created.id, {"reverb": {"size": 2}}, track.id)


def test_little_reverb_is_exported_in_stem(tmp_path):
    sr = 48000
    source = tmp_path / "click.wav"
    data = np.zeros((sr // 5, 2), dtype=np.float32)
    data[0] = 0.5
    sf.write(source, data, sr)
    project = Project(title="Reverb export", bpm=120)
    track = project.add_track(Track(name="Space", type=TrackType.VOCAL, volume=1.0))
    track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    track.effects.append(EffectInstance(type="little_reverb", little_reverb=ReverbSettings(preset="church", wet_percent=70)))
    output = tmp_path / "reverb-stems.zip"
    export_stems_zip(project, output, sample_rate=sr)
    extract = tmp_path / "reverb-extract"
    with zipfile.ZipFile(output) as archive:
        archive.extractall(extract)
    stem, _ = sf.read(extract / "01_Space.wav", always_2d=True)
    assert np.max(np.abs(stem[100:])) > 0.003
    assert np.max(np.abs(stem[100:])) < 0.1


def _tone_amplitude(data: np.ndarray, frequency: float, sr: int) -> float:
    segment = data[len(data) // 2:, 0].astype(np.float64)
    t = np.arange(len(segment)) / sr
    sine = np.sin(2 * np.pi * frequency * t)
    cosine = np.cos(2 * np.pi * frequency * t)
    return float(2 * np.hypot(np.dot(segment, sine), np.dot(segment, cosine)) / max(1, len(segment)))


def test_little_deesser_compresses_only_sibilant_band_and_listen_solos_detector():
    sr = 48000
    t = np.arange(sr) / sr
    low_tone = 0.25 * np.sin(2 * np.pi * 500 * t)
    high_tone = 0.25 * np.sin(2 * np.pi * 7000 * t)
    data = (low_tone + high_tone).astype(np.float32)[:, None]
    effect = EffectInstance(type="little_deesser", little_deesser=DeEsserSettings(threshold_db=-48, frequency_hz=5000, listen=False))
    processed = apply_effect_chain(data, sr, [effect])
    low_ratio = _tone_amplitude(processed, 500, sr) / 0.25
    high_ratio = _tone_amplitude(processed, 7000, sr) / 0.25
    assert low_ratio > 0.72
    assert high_ratio < 0.42

    effect.little_deesser.listen = True
    listened = apply_effect_chain(data, sr, [effect])
    listen_low_ratio = _tone_amplitude(listened, 500, sr) / 0.25
    listen_high_ratio = _tone_amplitude(listened, 7000, sr) / 0.25
    assert listen_low_ratio < 0.25
    assert listen_high_ratio > 0.65

    effect.little_deesser.listen = False
    effect.bypassed = True
    assert np.allclose(apply_effect_chain(data, sr, [effect]), data, atol=1e-6)


def test_little_deesser_validation_edit_and_export(tmp_path):
    with pytest.raises(ValueError, match="threshold"):
        DeEsserSettings(threshold_db=-61)
    with pytest.raises(ValueError, match="crossover"):
        DeEsserSettings(frequency_hz=1500)

    from bdf_studio.core.editing import add_effect, update_effect
    project = Project(title="Deess")
    track = project.add_track(Track(name="Vocal", type=TrackType.VOCAL))
    effect = add_effect(project, "little_deesser", track.id)
    updated = update_effect(project, effect.id, {"deesser": {"threshold_db": -40, "frequency_hz": 7500, "listen": True}}, track.id)
    assert updated.little_deesser.threshold_db == -40
    assert updated.little_deesser.frequency_hz == 7500
    assert updated.little_deesser.listen is True
    with pytest.raises(ValueError, match="unsupported deesser"):
        update_effect(project, effect.id, {"deesser": {"ratio": 9}}, track.id)

    sr = 48000
    source = tmp_path / "sibilant.wav"
    t = np.arange(sr) / sr
    sf.write(source, (0.2 * np.sin(2 * np.pi * 7000 * t)).astype(np.float32), sr)
    export_project = Project(title="Deess export", bpm=120)
    export_track = export_project.add_track(Track(name="Deess", type=TrackType.VOCAL, volume=1.0))
    export_track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    export_track.effects.append(EffectInstance(type="little_deesser", little_deesser=DeEsserSettings(threshold_db=-48, frequency_hz=5000)))
    output = tmp_path / "deess-stems.zip"
    export_stems_zip(export_project, output, sample_rate=sr)
    extract = tmp_path / "deess-extract"
    with zipfile.ZipFile(output) as archive:
        archive.extractall(extract)
    stem, _ = sf.read(extract / "01_Deess.wav", always_2d=True)
    assert _tone_amplitude(stem, 7000, sr) < 0.09


def test_vocal_eq_presets_have_real_frequency_dependent_shapes_and_export(tmp_path):
    sr = 48000
    t = np.arange(sr) / sr
    low_tone = (0.1 * np.sin(2 * np.pi * 180 * t)).astype(np.float32)[:, None]
    high_tone = (0.1 * np.sin(2 * np.pi * 8000 * t)).astype(np.float32)[:, None]

    def shaped(data, preset):
        effect = EffectInstance(type="vocal_eq")
        effect.vocal_eq.preset = preset
        return apply_effect_chain(data, sr, [effect])

    bright_high = shaped(high_tone, "bright")
    backing_high = shaped(high_tone, "backing")
    assert np.sqrt(np.mean(bright_high[len(bright_high)//2:] ** 2)) > np.sqrt(np.mean(high_tone[len(high_tone)//2:] ** 2)) * 1.3
    assert np.sqrt(np.mean(backing_high[len(backing_high)//2:] ** 2)) < np.sqrt(np.mean(high_tone[len(high_tone)//2:] ** 2)) * 0.8
    choir_low = shaped(low_tone, "choir")
    backing_low = shaped(low_tone, "backing")
    assert np.sqrt(np.mean(choir_low[len(choir_low)//2:] ** 2)) > np.sqrt(np.mean(backing_low[len(backing_low)//2:] ** 2)) * 1.2

    effect = EffectInstance(type="vocal_eq")
    effect.bypassed = True
    assert np.allclose(apply_effect_chain(high_tone, sr, [effect]), high_tone, atol=1e-6)
    with pytest.raises(ValueError, match="preset"):
        EffectInstance(type="vocal_eq", vocal_eq={"preset": "airy"})

    from bdf_studio.core.editing import add_effect, update_effect
    project = Project(title="Vocal EQ")
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    created = add_effect(project, "vocal_eq", track.id)
    updated = update_effect(project, created.id, {"vocal_eq": {"preset": "bright"}}, track.id)
    assert updated.vocal_eq.preset == "bright"
    with pytest.raises(ValueError, match="unsupported vocal_eq"):
        update_effect(project, created.id, {"vocal_eq": {"gain_db": 2}}, track.id)

    source = tmp_path / "air.wav"
    sf.write(source, np.column_stack([high_tone[:, 0], high_tone[:, 0]]), sr)
    export_project = Project(title="Vocal EQ export", bpm=120)
    export_track = export_project.add_track(Track(name="Air", type=TrackType.VOCAL, volume=1.0))
    export_track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=960))
    bright = EffectInstance(type="vocal_eq")
    bright.vocal_eq.preset = "bright"
    export_track.effects.append(bright)
    output = tmp_path / "veq-stems.zip"
    export_stems_zip(export_project, output, sample_rate=sr)
    extract = tmp_path / "veq-extract"
    with zipfile.ZipFile(output) as archive:
        archive.extractall(extract)
    stem, _ = sf.read(extract / "01_Air.wav", always_2d=True)
    assert np.sqrt(np.mean(stem[len(stem)//2:] ** 2)) > np.sqrt(np.mean(high_tone[len(high_tone)//2:] ** 2)) * 1.2


def test_little_limiter_hard_ceiling_lookahead_release_and_bypass():
    sr = 48000
    t = np.arange(sr // 4) / sr
    data = (np.sin(2 * np.pi * 440 * t) * 0.08).astype(np.float32)[:, None]
    data[2200] = 0.7
    effect = EffectInstance(type="little_limiter", little_limiter=LimiterSettings(
        gain_db=12.0,
        ceiling_db=-6.0,
        attack_ms=5.0,
        release_ms=120.0,
    ))
    processed = apply_effect_chain(data, sr, [effect])
    ceiling = 10 ** (-6 / 20)
    assert np.max(np.abs(processed)) <= ceiling + 1e-6
    # Lookahead is intentional in offline rendering: reduction ramps in before the future transient,
    # preserving the hard ceiling without adding any net output latency.
    gain_linear = 10 ** (12 / 20)
    assert np.max(np.abs(processed[2100:2195])) < np.max(np.abs(data[2100:2195])) * gain_linear * 0.96
    # Release persists after the impulse instead of reopening instantaneously.
    assert np.max(np.abs(processed[2210:2350])) < np.max(np.abs(data[2210:2350])) * gain_linear * 0.98
    assert len(processed) == len(data)

    effect.bypassed = True
    assert np.allclose(apply_effect_chain(data, sr, [effect]), data, atol=1e-6)
    effect.bypassed = False
    effect.active = False
    assert np.allclose(apply_effect_chain(data, sr, [effect]), data, atol=1e-6)


def test_little_limiter_validation_edit_and_export(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="0–24"):
        LimiterSettings(gain_db=25)
    with pytest.raises(ValueError, match="-12–0"):
        LimiterSettings(ceiling_db=1)
    with pytest.raises(ValueError, match="0.1–30"):
        LimiterSettings(attack_ms=50)
    with pytest.raises(ValueError, match="10–1000"):
        LimiterSettings(release_ms=5)

    project = Project(title="Limiter")
    track = project.add_track(Track(name="Limiter track", type=TrackType.AUDIO))
    from bdf_studio.core.editing import add_effect, update_effect
    created = add_effect(project, "little_limiter", track.id)
    updated = update_effect(project, created.id, {"limiter": {"gain_db": 6, "ceiling_db": -3, "attack_ms": 2, "release_ms": 160}}, track.id)
    assert updated.little_limiter.ceiling_db == -3
    assert updated.little_limiter.release_ms == 160
    with pytest.raises(ValueError, match="unsupported limiter fields"):
        update_effect(project, created.id, {"limiter": {"lookahead_ms": 10}}, track.id)

    sr = 24000
    source = tmp_path / "hot.wav"
    sine(source, 440, sr, seconds=0.5, amplitude=0.5)
    export_project = Project(title="Limiter export", bpm=120)
    export_track = export_project.add_track(Track(name="Hot", type=TrackType.AUDIO, volume=1.0))
    export_track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=480))
    export_track.effects.append(EffectInstance(type="little_limiter", little_limiter=LimiterSettings(gain_db=12, ceiling_db=-6, attack_ms=1, release_ms=50)))
    output = tmp_path / "limited-stems.zip"
    export_stems_zip(export_project, output, sample_rate=sr)
    extract = tmp_path / "limited-extract"
    with zipfile.ZipFile(output) as archive:
        archive.extractall(extract)
    stem, stem_sr = sf.read(extract / "01_Hot.wav", always_2d=True)
    assert stem_sr == sr
    assert np.max(np.abs(stem)) <= 10 ** (-6 / 20) + 1e-5

    captured = {}
    def capture(samples, output_path, sample_rate):
        captured["samples"] = samples.copy()
        return output_path
    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", capture)
    export_master_wav(export_project, tmp_path / "limited-master.wav", sample_rate=sr)
    assert np.max(np.abs(captured["samples"])) <= 10 ** (-6 / 20) + 1e-5


def test_effect_http_cli_and_mcp_atoms(tmp_path, monkeypatch):
    import json
    import os
    import subprocess
    import sys

    from fastapi.testclient import TestClient

    import bdf_studio.mcp_server as mcp_server
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    store = ProjectStore(tmp_path / "http-projects")
    monkeypatch.setattr(app_module, "store", store)
    project = store.create("FX HTTP")
    track = project.tracks[0]
    client = TestClient(app_module.app)
    response = client.post(f"/api/projects/{project.id}/tracks/{track.id}/effects", json={"type": "little_compressor"})
    assert response.status_code == 200, response.text
    effect = response.json()
    patch = client.patch(f"/api/projects/{project.id}/tracks/{track.id}/effects/{effect['id']}", json={"compressor": {"threshold_db": -30, "ratio": 5, "attack_ms": 5, "release_ms": 100, "makeup_db": 2}, "bypassed": True})
    assert patch.status_code == 200, patch.text
    assert patch.json()["little_compressor"]["threshold_db"] == -30
    assert patch.json()["bypassed"] is True
    invalid = client.patch(f"/api/projects/{project.id}/tracks/{track.id}/effects/{effect['id']}", json={"mid": {"gain_db": 99}})
    assert invalid.status_code == 422
    deleted = client.delete(f"/api/projects/{project.id}/tracks/{track.id}/effects/{effect['id']}")
    assert deleted.status_code == 200

    master = client.post(f"/api/projects/{project.id}/master-effects", json={"type": "little_reverb"})
    assert master.status_code == 200, master.text
    assert store.get(project.id).master_effects[0].type == "little_reverb"
    deesser = client.post(f"/api/projects/{project.id}/tracks/{track.id}/effects", json={"type": "little_deesser"})
    assert deesser.status_code == 200, deesser.text
    deesser_patch = client.patch(f"/api/projects/{project.id}/tracks/{track.id}/effects/{deesser.json()['id']}", json={"deesser": {"threshold_db": -36, "frequency_hz": 6800, "listen": True}})
    assert deesser_patch.status_code == 200, deesser_patch.text
    assert deesser_patch.json()["little_deesser"]["frequency_hz"] == 6800
    vocal_eq = client.post(f"/api/projects/{project.id}/tracks/{track.id}/effects", json={"type": "vocal_eq"})
    assert vocal_eq.status_code == 200, vocal_eq.text
    vocal_patch = client.patch(f"/api/projects/{project.id}/tracks/{track.id}/effects/{vocal_eq.json()['id']}", json={"vocal_eq": {"preset": "choir"}})
    assert vocal_patch.status_code == 200, vocal_patch.text
    assert vocal_patch.json()["vocal_eq"]["preset"] == "choir"
    limiter = client.post(f"/api/projects/{project.id}/tracks/{track.id}/effects", json={"type": "little_limiter"})
    assert limiter.status_code == 200, limiter.text
    limiter_patch = client.patch(f"/api/projects/{project.id}/tracks/{track.id}/effects/{limiter.json()['id']}", json={"limiter": {"gain_db": 6, "ceiling_db": -3, "attack_ms": 2, "release_ms": 150}})
    assert limiter_patch.status_code == 200, limiter_patch.text
    assert limiter_patch.json()["little_limiter"]["ceiling_db"] == -3

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-data")
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    def cli(*args):
        result = subprocess.run([sys.executable, "-m", "bdf_studio.cli", *args], cwd=os.getcwd(), env=env, encoding="utf-8", capture_output=True)
        assert result.returncode == 0, result.stderr + result.stdout
        return json.loads(result.stdout)
    cli_project = cli("create-project", "--title", "FX CLI")
    cli_track = cli("add-track", cli_project["id"], "--name", "FX track")
    cli_effect = cli("add-effect", cli_project["id"], cli_track["id"], "--type", "little_compressor")
    updated = cli("update-effect", cli_project["id"], cli_track["id"], cli_effect["id"], '{"compressor":{"threshold_db":-28},"active":true}')
    assert updated["little_compressor"]["threshold_db"] == -28
    removed = cli("delete-effect", cli_project["id"], cli_track["id"], cli_effect["id"])
    assert removed["deleted"] is True
    cli_limiter = cli("add-effect", cli_project["id"], cli_track["id"], "--type", "little_limiter")
    cli_limiter_updated = cli("update-effect", cli_project["id"], cli_track["id"], cli_limiter["id"], '{"limiter":{"ceiling_db":-4,"release_ms":180}}')
    assert cli_limiter_updated["little_limiter"]["ceiling_db"] == -4

    mcp_store = ProjectStore(tmp_path / "mcp-projects")
    monkeypatch.setattr(mcp_server, "store", mcp_store)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path / "mcp-data")
    mcp_project = mcp_store.create("FX MCP")
    added = json.loads(mcp_server.add_effect(mcp_project.id, "master", "little_reverb"))
    patched = json.loads(mcp_server.update_effect(mcp_project.id, "master", added["id"], {"reverb": {"preset": "hall", "wet_percent": 30}}))
    assert patched["little_reverb"]["preset"] == "hall"
    assert json.loads(mcp_server.delete_effect(mcp_project.id, "master", added["id"]))["deleted"] is True
    limiter_added = json.loads(mcp_server.add_effect(mcp_project.id, "master", "little_limiter"))
    limiter_patched = json.loads(mcp_server.update_effect(mcp_project.id, "master", limiter_added["id"], {"limiter": {"gain_db": 3, "ceiling_db": -2}}))
    assert limiter_patched["little_limiter"]["gain_db"] == 3
