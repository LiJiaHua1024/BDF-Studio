"""Stage A2 regression tests for master true-peak limiting, karaoke video templates, and USTX export."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import yaml
from PIL import Image

from bdf_studio.core.effects import apply_master_limiter
from bdf_studio.core.karaoke_style import validate_karaoke_style_patch
from bdf_studio.core.models import (
    AudioClip,
    EffectInstance,
    EnvelopePoint,
    LimiterSettings,
    Note,
    Project,
    Track,
    TrackType,
)
from bdf_studio.exporters.master import (
    export_lyrics_video,
    export_master_wav,
    karaoke_style_settings,
    render_lyrics_cover_frame,
)
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.importers.ustx import import_ustx


def _measure_ebur128_true_peak_db(wav_path: Path) -> float:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(wav_path),
            "-af",
            "ebur128=peak=true",
            "-f",
            "null",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    matches = re.findall(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", proc.stderr)
    assert matches, f"ebur128 peak not found in stderr: {proc.stderr[-400:]}"
    return float(matches[-1])


def test_fs4_isp_and_peaky_impulse_train_stay_below_minus_1_dbtp(tmp_path: Path):
    sr = 48000
    n = np.arange(sr * 2)
    isp_sine = (0.98 * np.sin(2.0 * np.pi * (sr / 4.0) * n / sr + np.pi / 4.0)).astype(np.float32)
    limiter = EffectInstance(type="master_limiter", master_limiter=LimiterSettings(gain_db=12.0, ceiling_db=-1.1))
    limited = apply_master_limiter(np.column_stack([isp_sine, isp_sine]), sr, limiter)
    isp_wav = tmp_path / "isp_limited.wav"
    sf.write(str(isp_wav), limited, sr, subtype="FLOAT")
    isp_tp = _measure_ebur128_true_peak_db(isp_wav)
    assert isp_tp <= -1.0, f"fs/4 ISP true peak exceeded -1.0 dBTP: {isp_tp}"

    # Peaky impulse train: 20-sample pulses at 0.95 every 4800 samples (0.4ms every 100ms)
    imp = np.zeros(sr * 2, dtype=np.float32)
    for start in range(0, sr * 2, 4800):
        imp[start : start + 20] = 0.95
    imp_src = tmp_path / "impulses.wav"
    sf.write(str(imp_src), np.column_stack([imp, imp]), sr, subtype="FLOAT")

    proj = Project(title="Peaky Impulse Master", bpm=120)
    track = proj.add_track(Track(name="Impulses", type=TrackType.AUDIO))
    track.clips.append(AudioClip(path=str(imp_src), start_ticks=0, duration_ticks=1920))
    master_out = tmp_path / "peaky_master.wav"
    export_master_wav(proj, master_out, sample_rate=sr)
    assert master_out.exists() and master_out.stat().st_size > 1000
    peaky_tp = _measure_ebur128_true_peak_db(master_out)
    assert peaky_tp <= -1.0, f"peaky impulse master true peak exceeded -1.0 dBTP: {peaky_tp}"


def test_karaoke_style_bool_coercion_scene_whitelist_and_cyan_waveform(tmp_path: Path):
    proj = Project(title="Karaoke Check", bpm=120)
    vt = proj.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vt.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    proj.metadata["karaoke_style"] = {
        "background_motion": "false",
        "show_title": "false",
        "show_brand": "false",
        "lyric_bold": "false",
        "scene_template": "UNKNOWN_XYZ_" + ("A" * 100),
    }
    effective = karaoke_style_settings(proj)
    assert effective["background_motion"] is False
    assert effective["show_title"] is False
    assert effective["show_brand"] is False
    assert effective["lyric_bold"] is False
    assert effective["scene_template"] == "custom"

    with pytest.raises(ValueError, match="scene_template"):
        validate_karaoke_style_patch({"scene_template": "UNKNOWN_XYZ"})

    # Verify stage-lights waveform renders cyan (#67d8ff) rather than dark maroon
    wav = tmp_path / "tone.wav"
    t = np.arange(48000) / 48000.0
    x = (0.4 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    sf.write(str(wav), np.column_stack([x, x]), 48000)
    proj.metadata["karaoke_style"] = {
        "scene_template": "stage-lights",
        "background_theme": "midnight",
        "background_effect": "stage",
        "visualizer": "waveform",
        "visualizer_color": "#67d8ff",
        "visualizer_position": "bottom",
    }
    mp4 = tmp_path / "stage_lights.mp4"
    export_lyrics_video(proj, wav, mp4)
    png = tmp_path / "stage_frame.png"
    subprocess.run(
        ["ffmpeg", "-y", "-nostdin", "-ss", "0.5", "-i", str(mp4), "-frames:v", "1", str(png)],
        check=True,
        capture_output=True,
    )
    arr = np.array(Image.open(png))[868:1008, :, :3]
    p95 = np.percentile(arr.reshape(-1, 3), 95, axis=0)
    assert p95[2] > p95[0] + 40, f"expected cyan waveform (B >> R), got p95 RGB {p95.tolist()}"

    # Scaled 270x480 stage_pulse cover frame renders cleanly
    proj.metadata["karaoke_style"] = {
        "scene_template": "live-stage-pulse",
        "aspect_ratio": "9:16",
        "background_effect": "stage_pulse",
        "accent_color": "#ff5f9e",
    }
    cover = tmp_path / "stage_pulse_cover.png"
    render_lyrics_cover_frame(proj, wav, cover)
    assert Image.open(cover).size == (270, 480)


def test_ustx_octave_jump_roundtrip_negative_curve_and_no_parent_traversal(tmp_path: Path):
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    src_wav = outside_dir / "external_clip.wav"
    sf.write(str(src_wav), np.zeros((24000, 2), dtype=np.float32), 24000)

    proj = Project(title="USTX Leap", bpm=120)
    vt = proj.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vt.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=66, lyric="你", pitch_snap_first=True),
        Note(start_ticks=480, duration_ticks=480, pitch=78, lyric="好", pitch_snap_first=True),
    ]
    vt.automation.dynamic = [EnvelopePoint.model_construct(ticks=-100, value=0.5)]
    at = proj.add_track(Track(name="Audio", type=TrackType.AUDIO))
    at.clips.append(AudioClip(path=str(src_wav), start_ticks=0, duration_ticks=480))

    export_dir = tmp_path / "exports" / "nested"
    ustx_path = export_dir / "leap.ustx"
    export_ustx(proj, ustx_path)
    raw = yaml.safe_load(ustx_path.read_text(encoding="utf-8"))
    assert raw["voice_parts"][0]["curves"][0]["xs"] == [0]
    rel = raw["wave_parts"][0]["relative_path"]
    assert ".." not in Path(rel).parts
    assert rel.endswith("external_clip.wav")

    # Roundtrip with allow_external_waves=False succeeds without ValidationError
    reimported = import_ustx(ustx_path, allow_external_waves=False)
    assert [n.pitch for n in reimported.tracks[0].notes] == [66, 78]
