"""Regression tests for Wave 30 Helium QA backend, core, engine, and MCP fixes."""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from pydantic import ValidationError

from bdf_studio.core import diffsinger_library, editing
from bdf_studio.core.models import (
    ChordClip,
    ChordEvent,
    Project,
    TimeSignaturePoint,
    Track,
    TrackType,
    Vibrato,
    VideoClip,
)
from bdf_studio.engines import diffsinger_phonemes
from bdf_studio.importers.ustx import _vibrato

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_w30_d5_01_and_07_vibrato_fast_ustx_period_and_finiteness():
    vib = _vibrato({"length": 50.0, "period": 10.0, "depth": 30.0})
    assert vib is not None
    assert vib.frequency_hz == pytest.approx(100.0)
    assert _vibrato({"length": 50.0, "period": 5.0, "depth": 30.0}).frequency_hz == pytest.approx(200.0)

    for bad_kw in (
        {"frequency_hz": 0.0},
        {"frequency_hz": 201.0},
        {"frequency_hz": float("nan")},
        {"start_ratio": float("nan")},
        {"depth_cents": float("inf")},
        {"phase": float("-inf")},
        {"attack_ratio": float("nan")},
        {"release_ratio": float("nan")},
    ):
        with pytest.raises(ValidationError):
            Vibrato(**bad_kw)


def test_w30_d3_05_ripple_delete_updates_chords_video_and_signature_map():
    proj = Project(title="Ripple Global Lanes", ppq=480)
    proj.tracks.append(Track(name="Audio", type=TrackType.AUDIO))
    # One 4/4 bar = 1920 ticks; delete bar 1 (1920..3840).
    proj.signature_map = [TimeSignaturePoint(bar=2, numerator=3, denominator=4)]
    proj.chord_track.clips = [
        ChordClip(
            id="cc_after",
            start_ticks=3840,
            duration_ticks=960,
            chords=[ChordEvent(start_ticks=0, duration_ticks=960, root=0, quality="maj")],
        ),
        ChordClip(
            id="cc_overlap",
            start_ticks=960,
            duration_ticks=1920,
            loop_count=1,  # covers 960..4800
            chords=[ChordEvent(start_ticks=0, duration_ticks=1920, root=7, quality="maj")],
        ),
    ]
    proj.video_track.clip = VideoClip(path="/tmp/fake.mp4", start_ticks=3840, duration_ticks=1920)

    editing.ripple_delete_time_range(proj, 1920, 3840)

    cc_after = next(c for c in proj.chord_track.clips if c.id == "cc_after")
    assert cc_after.start_ticks == 1920
    cc_overlap = next(c for c in proj.chord_track.clips if c.id == "cc_overlap")
    assert cc_overlap.loop_count == 0
    assert cc_overlap.start_ticks == 960
    assert cc_overlap.duration_ticks == 1920
    assert proj.video_track.clip is not None
    assert proj.video_track.clip.start_ticks == 1920
    assert len(proj.signature_map) == 1
    assert proj.signature_map[0].bar == 1


def test_w30_d5_02_cli_server_cancel_url_encodes_job_id():
    cli_src = (REPO_ROOT / "bdf_studio" / "cli.py").read_text(encoding="utf-8")
    idx = cli_src.index("def server_cancel_job(")
    body = cli_src[idx:idx + 500]
    assert 'urllib.parse.quote(str(job_id), safe="")' in body
    assert "/api/jobs/{encoded_job_id}/cancel" in body


def test_w30_d5_03_and_04_video_composer_refetch_and_orphan_cancel():
    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    idx = app_src.index("async def generate_video_composer_music(")
    body = app_src[idx:idx + 1800]
    assert "project = await asyncio.to_thread(get_project, project_id)" in body
    assert "await asyncio.to_thread(render_service.cancel_job, job.id)" in body

    mcp_src = (REPO_ROOT / "bdf_studio" / "mcp_server.py").read_text(encoding="utf-8")
    midx = mcp_src.index("fresh, session = await asyncio.to_thread(_commit_video_session)")
    mbody = mcp_src[max(0, midx - 40):midx + 260]
    assert "except Exception:" in mbody
    assert "await asyncio.to_thread(service.cancel_job, job.id)" in mbody


def test_w30_d5_05_mcp_async_tools_offload_notifications():
    mcp_src = (REPO_ROOT / "bdf_studio" / "mcp_server.py").read_text(encoding="utf-8")
    assert "async def _notify_web_async(" in mcp_src
    assert "async def _notify_project_id_async(" in mcp_src
    tree = ast.parse(mcp_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            seg = ast.get_source_segment(mcp_src, node) or ""
            assert "notify_web(_store().get(project_id))" not in seg, node.name
            assert "notify_web(result[" not in seg, node.name
            assert "_store().save(project)" not in seg or "asyncio.to_thread(_store().save, project)" in seg, node.name
            if "notify_generated_sound_pool_entry(" in seg:
                assert "asyncio.to_thread(notify_generated_sound_pool_entry, project_id, job.id)" in seg, node.name


def test_w30_d5_06_diffsinger_import_path_rejects_top_level_symlink(tmp_path: Path):
    lib = diffsinger_library.DiffSingerLibrary(tmp_path / "lib")
    real_vb = tmp_path / "real_vb"
    real_vb.mkdir()
    (real_vb / "dsconfig.yaml").write_text("acoustic: model.onnx\n", encoding="utf-8")
    sym_vb = tmp_path / "sym_vb"
    try:
        sym_vb.symlink_to(real_vb)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")
    with pytest.raises(ValueError, match="symlink"):
        lib.import_path(sym_vb)


def test_w30_d6_01_diffsinger_mixed_rejects_dangling_apostrophe():
    import re

    from bdf_studio.core.phonemes import _ENGLISH_WORD_PATTERN

    src = inspect.getsource(diffsinger_phonemes)
    assert "_ENGLISH_WORD_PATTERN" in src
    assert "[A-Za-z']+" not in src
    assert re.fullmatch(_ENGLISH_WORD_PATTERN, "'") is None
    assert re.fullmatch(_ENGLISH_WORD_PATTERN, "''") is None
    assert re.fullmatch(_ENGLISH_WORD_PATTERN, "don't") is not None
    assert re.fullmatch(_ENGLISH_WORD_PATTERN, "'Cause") is not None
    assert re.fullmatch(_ENGLISH_WORD_PATTERN, "in'") is not None


def test_w30_edited_python_files_parse():
    for rel in (
        "bdf_studio/core/models.py",
        "bdf_studio/core/editing.py",
        "bdf_studio/core/diffsinger_library.py",
        "bdf_studio/cli.py",
        "bdf_studio/server/app.py",
        "bdf_studio/mcp_server.py",
        "bdf_studio/engines/diffsinger_phonemes.py",
    ):
        ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
