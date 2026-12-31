"""Regression tests for Wave 27 Helium QA backend, importer, MCP, Tauri, and DiffSinger fixes."""
from __future__ import annotations

import ast
import inspect
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from bdf_studio.core import speech_storyboard as speech_storyboard_mod
from bdf_studio.core.platform_utils import safe_project_id
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sound_pool import pool_root
from bdf_studio.core.templates import LocalTemplateLibrary
from bdf_studio.engines import diffsinger as diffsinger_mod
from bdf_studio.engines.diffsinger_phonemes import _JA_MORA_FALLBACK
from bdf_studio.importers.ufdata import import_ufdata
from bdf_studio.importers.ustx import import_ustx

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("bad_id", ["", "../escape", "a/b", "a\\b", "CON", "nul", "COM1", "has space", "a.b", "x" * 129])
def test_w27_d5_01_safe_project_id_rejects_invalid_ids(bad_id: str, tmp_path: Path):
    with pytest.raises(ValueError, match="Invalid project id"):
        safe_project_id(bad_id)

    store = ProjectStore(tmp_path / "projects")
    with pytest.raises(ValueError, match="Invalid project id"):
        store.get(bad_id)
    with pytest.raises(ValueError, match="Invalid project id"):
        store.delete(bad_id)
    with pytest.raises(ValueError, match="Invalid project id"):
        pool_root(tmp_path, bad_id)
    with pytest.raises(ValueError, match="Invalid project id"):
        speech_storyboard_mod.speech_storyboard_path(tmp_path, bad_id)


def test_w27_d5_01_render_service_uses_project_dir_and_app_canonical_id():
    rs_src = (REPO_ROOT / "bdf_studio" / "server" / "render_service.py").read_text(encoding="utf-8")
    assert "def _project_dir(self, project_id: str" in rs_src
    assert "self.render_root / project_id" not in rs_src
    assert 'sound_inputs" / project_id' not in rs_src

    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    assert "return render_service.predicted_f0_payload(project.id, track_id)" in app_src
    assert "pool_root(DATA, project.id)" in app_src
    assert "load_speech_storyboard_rows(DATA, project.id)" in app_src
    assert "save_speech_storyboard_rows(DATA, project.id, payload.rows)" in app_src


def test_w27_d5_02_importers_use_default_title(tmp_path: Path):
    ustx_file = tmp_path / "tmp_random_name.ustx"
    ustx_file.write_text("tempos:\n  - position: 0\n    bpm: 120\ntracks: []\nvoice_parts: []\n", encoding="utf-8")
    proj_ustx = import_ustx(ustx_file, default_title="My Real Song")
    assert proj_ustx.title == "My Real Song"

    ufdata_file = tmp_path / "tmp_random_name.ufdata"
    ufdata_file.write_text(
        json.dumps({"formatVersion": 1, "project": {"tempos": [], "timeSignatures": [], "tracks": []}}),
        encoding="utf-8",
    )
    proj_ufdata = import_ufdata(ufdata_file, default_title="My Ufdata Song")
    assert proj_ufdata.title == "My Ufdata Song"


def test_w27_d5_03_mcp_create_job_calls_offloaded_to_thread():
    src = (REPO_ROOT / "bdf_studio" / "mcp_server.py").read_text(encoding="utf-8")
    assert "service.create_job(" not in src
    assert src.count("await asyncio.to_thread(\n        service.create_job,") + src.count("await asyncio.to_thread(service.create_job,") >= 12


def test_w27_d5_04_speech_storyboard_uses_read_text_shared():
    src = inspect.getsource(speech_storyboard_mod.load_speech_storyboard_rows)
    assert "read_text_shared(" in src
    assert "path.read_text(" not in src


def test_w27_d5_05_templates_reject_reserved_id_and_lock(tmp_path: Path):
    src = (REPO_ROOT / "bdf_studio" / "core" / "templates.py").read_text(encoding="utf-8")
    assert "original_id.upper() in _WINDOWS_RESERVED_NAMES" in src
    assert 'exclusive_file_lock(self.root / ".templates.lock")' in src

    store = ProjectStore(tmp_path / "projects")
    proj = store.create("Valid Template Source")
    lib = LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances")
    meta = lib.save_template(proj, "Valid")
    valid_pkg = tmp_path / "valid.bdf-template.zip"
    lib.export_template(meta["id"], valid_pkg)

    bad_pkg = tmp_path / "bad.bdf-template.zip"
    with zipfile.ZipFile(valid_pkg, "r") as zin, zipfile.ZipFile(bad_pkg, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "bdf-template.json":
                doc = json.loads(data.decode("utf-8"))
                doc["template_id"] = "CON"
                data = json.dumps(doc).encode("utf-8")
            elif item.filename == "template.json":
                doc = json.loads(data.decode("utf-8"))
                doc["id"] = "CON"
                data = json.dumps(doc).encode("utf-8")
            zout.writestr(item, data)

    with pytest.raises(ValueError, match="unsafe template id"):
        lib.import_template(bad_pkg)


def test_w27_d5_06_app_passes_flash_client_to_video_scoring():
    src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    assert "flash_client=render_service.flash_client" in src


def test_w27_d6_01_and_02_tauri_lib_rs_guards():
    src = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "let _ = f.sync_data();" in src
    assert "for attempt in 0..4" in src
    assert "Duration::from_secs(2)" in src
    assert "for _ in 0..6" in src

    idx_probe = src.index("if probe_health_with_nonce(port, Some(&health_nonce)) {")
    snippet = src[idx_probe:idx_probe + 420]
    assert "shared.generation.lock()" in snippet
    assert snippet.index("shared.generation.lock()") < snippet.index("set_status(")


def test_w27_d6_03_diffsinger_non_finite_guards():
    src = (REPO_ROOT / "bdf_studio" / "engines" / "diffsinger.py").read_text(encoding="utf-8")
    assert "math.isfinite(float(v)) and float(v) >= 0.5" in src
    assert "if len(pitch_pred) != total_frames or not np.isfinite(pitch_pred).all():" in src
    assert 'raise EngineUnavailable("DiffSinger acoustic model produced non-finite mel values")' in src
    assert 'raise EngineUnavailable("DiffSinger vocoder produced non-finite waveform samples")' in src
    assert 'raise EngineUnavailable("DiffSinger produced non-finite audio samples")' in src
    assert "if len(timeline) and not np.isfinite(timeline).all():" in src
    assert "timeline = np.nan_to_num(timeline" not in src


def test_w27_d6_04_ja_mora_fallback_entries():
    for mora, expected in {
        "tsa": ["ts", "a"],
        "tsi": ["ts", "i"],
        "tse": ["ts", "e"],
        "tso": ["ts", "o"],
        "wao": ["w", "a", "o"],
    }.items():
        assert _JA_MORA_FALLBACK.get(mora) == expected


def test_w27_d6_05_phrase_cache_key_includes_variance_mtime(tmp_path: Path):
    ac = tmp_path / "acoustic.onnx"
    var = tmp_path / "variance.onnx"
    voc = tmp_path / "vocoder.onnx"
    ac.write_bytes(b"a")
    var.write_bytes(b"v1")
    voc.write_bytes(b"w")

    engine = diffsinger_mod.DiffSingerEngine.__new__(diffsinger_mod.DiffSingerEngine)
    vb = SimpleNamespace(id="vb1", acoustic_path=str(ac), variance_path=str(var))
    vocoder = SimpleNamespace(id="voc1", model_path=str(voc))
    arr = np.zeros(8, dtype=np.float32)

    key1 = engine._phrase_cache_key(
        vb, vocoder, [], arr, arr, arr, arr, arr, arr, 20, 1.0, 0, 44100, {}, "fp32"
    )
    var.write_bytes(b"v2-changed")
    import os
    st = var.stat()
    os.utime(var, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    key2 = engine._phrase_cache_key(
        vb, vocoder, [], arr, arr, arr, arr, arr, arr, 20, 1.0, 0, 44100, {}, "fp32"
    )
    assert key1 != key2

    # Sanity check syntax of edited Python files
    for rel in [
        "bdf_studio/core/platform_utils.py",
        "bdf_studio/core/project_store.py",
        "bdf_studio/core/sound_pool.py",
        "bdf_studio/core/speech_storyboard.py",
        "bdf_studio/core/templates.py",
        "bdf_studio/server/render_service.py",
        "bdf_studio/server/app.py",
        "bdf_studio/importers/ustx.py",
        "bdf_studio/importers/ufdata.py",
        "bdf_studio/mcp_server.py",
        "bdf_studio/engines/diffsinger.py",
        "bdf_studio/engines/diffsinger_phonemes.py",
    ]:
        ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
