"""Regression tests for Wave 31 Helium QA backend, core, engine, and script fixes."""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bdf_studio.core import editing, phonemes
from bdf_studio.core.models import (
    ChordClip,
    ChordEvent,
    Project,
    TimeSignaturePoint,
    Track,
    TrackType,
    VideoClip,
)
from bdf_studio.core.video import validate_video_track
from bdf_studio.engines import acemusic_flash, acestep, diffsinger, diffsinger_phonemes
from bdf_studio.server import app as app_mod

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_w31_d5_01_and_02_ripple_delete_video_fades_and_offset():
    proj = Project(title="Video Ripple", ppq=480, bpm=120.0)
    proj.tracks.append(Track(name="Audio", type=TrackType.AUDIO))
    proj.video_track.clip = VideoClip(
        path="/tmp/fake.mp4",
        start_ticks=0,
        duration_ticks=3840,
        fade_in_ms=2000,
        fade_out_ms=1000,
    )
    editing.ripple_delete_time_range(proj, 0, 2400)
    vc = proj.video_track.clip
    assert vc is not None
    assert vc.offset_ticks == 2400
    assert vc.duration_ticks == 1440
    assert vc.fade_in_ms == 0
    assert vc.fade_out_ms == 1000
    validate_video_track(proj)

    # Middle deletion inside a single continuous video clip must fail loudly without mutating (DIFF-GAP-CORE-02)
    proj2 = Project(title="Video Mid Cut", ppq=480, bpm=120.0)
    proj2.tracks.append(Track(name="Audio", type=TrackType.AUDIO))
    proj2.video_track.clip = VideoClip(
        path="/tmp/fake.mp4",
        start_ticks=0,
        duration_ticks=3840,
        fade_out_ms=1500,
    )
    with pytest.raises(ValueError, match="video clip"):
        editing.ripple_delete_time_range(proj2, 960, 2880)
    assert proj2.video_track.clip is not None
    assert proj2.video_track.clip.duration_ticks == 3840
    assert proj2.video_track.clip.fade_out_ms == 1500
    validate_video_track(proj2)


def test_w31_d5_03_ripple_delete_chord_unroll_unique_ids():
    proj = Project(title="Chord Unique IDs", ppq=480)
    proj.tracks.append(Track(name="Audio", type=TrackType.AUDIO))
    proj.chord_track.clips = [
        ChordClip(
            id="cc1",
            start_ticks=0,
            duration_ticks=1920,
            loop_count=1,
            chords=[ChordEvent(id="ch1", start_ticks=0, duration_ticks=480, root=0)],
        )
    ]
    editing.ripple_delete_time_range(proj, 480, 960)
    ids = [ch.id for clip in proj.chord_track.clips for ch in clip.chords]
    assert len(ids) == 2
    assert len(set(ids)) == 2


def test_w31_d5_04_ripple_delete_signature_map_case_a_and_b():
    # Case A: deleting bar 2 (3/4, ticks 3840..5280) shifts bar 4 (6/8, tick 6720) to tick 5280
    proj_a = Project(title="Sig A", ppq=480)
    proj_a.tracks.append(Track(name="Audio", type=TrackType.AUDIO))
    proj_a.signature_map = [
        TimeSignaturePoint(bar=2, numerator=3, denominator=4),
        TimeSignaturePoint(bar=4, numerator=6, denominator=8),
    ]
    editing.ripple_delete_time_range(proj_a, 3840, 5280)
    assert [(pt.bar, pt.numerator, pt.denominator, proj_a.ticks_for_bar(pt.bar)) for pt in proj_a.signature_map] == [
        (2, 3, 4, 3840),
        (3, 6, 8, 5280),
    ]

    # Case B: deleting from tick 0 to bar 2 (3/4) promotes 3/4 to base time_signature
    proj_b = Project(title="Sig B", ppq=480)
    proj_b.tracks.append(Track(name="Audio", type=TrackType.AUDIO))
    proj_b.signature_map = [TimeSignaturePoint(bar=2, numerator=3, denominator=4)]
    editing.ripple_delete_time_range(proj_b, 0, 3840)
    assert (proj_b.time_signature.numerator, proj_b.time_signature.denominator) == (3, 4)
    assert proj_b.signature_map == []


def test_w31_d5_05_render_route_invalid_project_id_returns_400():
    client = TestClient(app_mod.app)
    r = client.post("/api/projects/CON/render/vocal", json={"track_id": "t1"})
    assert r.status_code == 400


def test_w31_d6_01_parse_scalar_value_handles_quoted_inline_comments():
    assert diffsinger_phonemes._parse_scalar_value("'a' # 'note'") == "a"
    assert diffsinger_phonemes._parse_scalar_value('"a" # "note"') == "a"
    assert diffsinger_phonemes._parse_scalar_value("'it''s' # 'ok'") == "it's"
    assert diffsinger_phonemes._parse_scalar_value('"a\\"b" # "ok"') == 'a"b'


def test_w31_d6_02_core_phonemes_multi_apostrophe_mixed():
    assert phonemes.phonemes_for_text("shouldn't've", "mixed")
    assert phonemes.phonemes_for_text("rock'n'roll", "mixed-yue")


def test_w31_d6_03_and_04_nan_guards_in_acestep_and_flash(tmp_path: Path):
    fake_src = tmp_path / "src.wav"
    fake_src.write_bytes(b"")
    engine = acestep.ACEStepEngine.__new__(acestep.ACEStepEngine)
    with pytest.raises(ValueError, match="finite"):
        engine.repaint(fake_src, tmp_path / "out.wav", 1.0, float("nan"), "cap")
    with pytest.raises(ValueError, match="finite"):
        engine.repaint(fake_src, tmp_path / "out.wav", float("nan"), 2.0, "cap")

    client = acemusic_flash.AceMusicFlashClient.__new__(acemusic_flash.AceMusicFlashClient)
    with pytest.raises(acemusic_flash.FlashRequestError):
        client.create_session(caption="test", duration=float("nan"))
    with pytest.raises(acemusic_flash.FlashRequestError):
        client.retake_session("sess_abc123", seconds=float("nan"))


def test_w31_d6_05_and_06_longform_fixture_guard_and_diffsinger_tmp_uuid():
    longform = (REPO_ROOT / "scripts" / "verify_gpu_longform.py").read_text(encoding="utf-8")
    check_idx = longform.index('if (os.environ.get("BDF_STUDIO_CI_SYNTH_FIXTURE") or "").strip() == "1":')
    pop_idx = longform.index('os.environ.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)')
    assert check_idx < pop_idx

    ds_src = inspect.getsource(diffsinger)
    assert 'tmp_wav = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.wav")' in ds_src


def test_w31_edited_python_files_parse():
    for rel in (
        "bdf_studio/core/models.py",
        "bdf_studio/core/video.py",
        "bdf_studio/core/editing.py",
        "bdf_studio/core/phonemes.py",
        "bdf_studio/exporters/video.py",
        "bdf_studio/exporters/master.py",
        "bdf_studio/server/app.py",
        "bdf_studio/engines/diffsinger_phonemes.py",
        "bdf_studio/engines/acestep.py",
        "bdf_studio/engines/acemusic_flash.py",
        "bdf_studio/engines/diffsinger.py",
        "scripts/verify_gpu_longform.py",
    ):
        ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
