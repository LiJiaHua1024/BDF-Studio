"""Regression tests for Wave 24 Helium QA backend, engine, and Tauri fixes."""
from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

from bdf_studio.core.models import (
    EnvelopePoint,
    Note,
    Project,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.engines.diffsinger import DiffSingerEngine
from bdf_studio.engines.soulx import _metadata_language_for_track
from bdf_studio.exporters.svp import export_svp
from bdf_studio.importers.svp import import_svp
from bdf_studio.server.render_service import RenderService

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_w24_d5_01_05_render_service_async_and_job_snapshot():
    src = inspect.getsource(RenderService.create_music_enhancement_job_async)
    assert "asyncio.to_thread(self.prepare_music_enhancement_input" in src
    assert "asyncio.to_thread(self._create_music_enhancement_job_from_input" in src

    pred_src = inspect.getsource(RenderService.predicted_f0_payload)
    assert "self.snapshot_jobs()" in pred_src
    assert "self.jobs.values()" not in pred_src


def test_w24_d5_02_async_endpoints_offload_media_entry_and_import_save():
    src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    async_targets = {
        "upload_file",
        "import_mixed_arrangement_files_endpoint",
        "import_audio_files_endpoint",
        "import_audio_clip",
        "import_flash_session_endpoint",
        "import_audio_file",
    }
    found: dict[str, ast.AsyncFunctionDef] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name in async_targets:
            found[node.name] = node
    assert set(found) == async_targets

    for fn_name in (
        "upload_file",
        "import_mixed_arrangement_files_endpoint",
        "import_audio_files_endpoint",
        "import_audio_clip",
        "import_flash_session_endpoint",
    ):
        segment = ast.get_source_segment(src, found[fn_name]) or ""
        assert "await asyncio.to_thread(media_entry" in segment, f"{fn_name} must offload media_entry"
        assert "media_entry(" not in segment.replace("to_thread(media_entry,", "")

    import_audio_seg = ast.get_source_segment(src, found["import_audio_file"]) or ""
    assert "validate_project_editing_invariants(imported)" in import_audio_seg
    assert "store.save(imported)" in import_audio_seg
    assert "await asyncio.to_thread(_import_audio_work)" in import_audio_seg


def test_w24_d5_03_svp_roundtrip_preserves_gender_automation(tmp_path):
    project = Project(title="SVP Gender", bpm=120)
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="啊"))
    track.automation.gender = [
        EnvelopePoint(ticks=0, value=0.25, curve="linear"),
        EnvelopePoint(ticks=480, value=0.85, curve="linear"),
    ]
    out_svp = tmp_path / "gender.svp"
    export_svp(project, out_svp)
    imported = import_svp(out_svp)
    assert len(imported.tracks) == 1
    pts = imported.tracks[0].automation.gender
    assert len(pts) >= 2
    assert abs(pts[0].value - 0.25) < 0.02
    assert abs(pts[-1].value - 0.85) < 0.02


def test_w24_d5_04_svp_unnamed_track_index_not_shadowed_by_phonemes(tmp_path):
    payload = {
        "version": 153,
        "time": {"meter": [{"index": 0, "numerator": 4, "denominator": 4}], "tempo": [{"position": 0, "bpm": 120}]},
        "library": [],
        "tracks": [
            {
                "name": "",
                "dispColor": "ff7d97b9",
                "mainGroup": {
                    "notes": [
                        {
                            "onset": 0,
                            "duration": 1411200000,
                            "pitch": 60,
                            "lyrics": "la",
                            "phonemes": "l a",
                            "attributes": {"dur": [0.3, 0.7]},
                        }
                    ],
                    "parameters": {},
                },
                "mainRef": {"groupID": "", "blickOffset": 0, "pitchOffset": 0, "isInstrumental": False, "database": {}},
                "groups": [],
            }
        ],
    }
    svp_path = tmp_path / "unnamed.svp"
    svp_path.write_text(json.dumps(payload), encoding="utf-8")
    imported = import_svp(svp_path)
    assert imported.tracks[0].name == "Track 1"


def test_w24_d5_06_cli_batch_imports_lock_and_cleanup_on_save():
    src = (REPO_ROOT / "bdf_studio" / "cli.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for name in ("cmd_import_audio_files", "cmd_import_arrangement_files"):
        seg = ast.get_source_segment(src, funcs[name]) or ""
        assert "with project_mutation_lock(store, args.project):" in seg
        idx_try = seg.find("try:")
        idx_save = seg.find("store.save(project)")
        idx_except = seg.find("except Exception:")
        assert idx_try != -1 and idx_try < idx_save < idx_except


def test_w24_d6_01_02_tauri_supervisor_race_and_encoded_subwindow_url():
    src = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "fn terminate_child_process(mut child: Child)" in src
    assert "let (superseded, replaced_child) = match shared.generation.lock()" in src
    assert "terminate_child_process(stale);" in src
    assert '!matches!(normalized_kind.as_str(), "mixer" | "video" | "setup" | "jobs")' in src
    assert "url.query_pairs_mut()" in src
    assert 'qp.append_pair("project", pid);' in src


def test_w24_d6_03_soulx_metadata_language_ignores_disabled_clips():
    track = Track(name="Mixed", type=TrackType.VOCAL, language="mixed")
    track.vocal_clips.append(VocalClip(id="active_en", name="EN", start_ticks=0, duration_ticks=1920, disabled=False))
    track.vocal_clips.append(VocalClip(id="disabled_zh", name="ZH", start_ticks=1920, duration_ticks=1920, disabled=True))
    track.notes.extend([
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="hello", clip_id="active_en"),
        Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="world", clip_id="active_en"),
        Note(start_ticks=1920, duration_ticks=480, pitch=60, lyric="你", clip_id="disabled_zh"),
        Note(start_ticks=2400, duration_ticks=480, pitch=62, lyric="好", clip_id="disabled_zh"),
        Note(start_ticks=2880, duration_ticks=480, pitch=64, lyric="啊", clip_id="disabled_zh"),
    ])
    assert _metadata_language_for_track(track) == "English"


def test_w24_d6_04_midi_ddsp_sample_cc_does_not_leak_future_values():
    src = (REPO_ROOT / "bdf_studio" / "engines" / "midi_ddsp_render.py").read_text(encoding="utf-8")
    assert "value: float | None = None" in src
    assert "value = points[0][1]" not in src


def test_w24_d6_05_diffsinger_fp32_fallback_is_sticky():
    engine = DiffSingerEngine.__new__(DiffSingerEngine)
    src = (REPO_ROOT / "bdf_studio" / "engines" / "diffsinger.py").read_text(encoding="utf-8")
    assert "self._fp32_fallback_models: set[str] = set()" in src
    assert "force_fp32 = use_cpu_only or resolved_str in self._fp32_fallback_models" in src
    assert "self._fp32_fallback_models.add(resolved_ac)" in src
    assert "self._fp32_fallback_models.clear()" in src
    assert engine is not None
