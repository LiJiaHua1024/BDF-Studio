"""Regression tests for Wave 26 Helium QA backend, exporter, engine, and Tauri fixes."""
from __future__ import annotations

import inspect
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core import audio_file_imports
from bdf_studio.core.models import EnvelopePoint, Note, Project, Track, TrackType
from bdf_studio.core.platform_utils import atomic_write_bytes, sanitize_filename_component
from bdf_studio.core.vocal_rendering import _continuation_seed_for_clip, _localized_envelope_segment
from bdf_studio.engines import acestep as acestep_mod
from bdf_studio.engines import separation as separation_mod
from bdf_studio.engines import soulx as soulx_mod
from bdf_studio.engines import soulx_worker as soulx_worker_mod
from bdf_studio.importers.ustx import import_ustx
from bdf_studio.server import render_service as render_service_mod

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_w26_d1_backend_clip_local_parity_helpers():
    # '+' continuation with preceding rest resets seed -> raises
    track = Track(name="Lead", type=TrackType.VOCAL, language="zh")
    n0 = Note(start_ticks=0, duration_ticks=240, pitch=60, lyric="la")
    n_rest = Note(start_ticks=240, duration_ticks=240, pitch=60, lyric="sil")
    n_plus = Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="+")
    track.notes = [n0, n_rest, n_plus]
    with pytest.raises(Exception, match="continuation"):
        _continuation_seed_for_clip(track, [n_plus])

    # absolute_pitch outside clip omits synthetic boundary points
    pts = [EnvelopePoint(ticks=100, value=0.0, curve="linear", voiced=False, absolute_pitch=60.0)]
    seg = _localized_envelope_segment(pts, 480, 960)
    assert seg == []


def test_w26_d5_02_sanitize_filename_utf8_and_multi_ext_reserved():
    long_cjk = sanitize_filename_component("歌" * 90, fallback="bdf-studio", preserve_spaces=True)
    assert len(long_cjk.encode("utf-8")) <= 180
    assert sanitize_filename_component("CON.tar.gz") == "_CON.tar.gz"
    assert sanitize_filename_component("nul.backup.wav") == "_nul.backup.wav"


def test_w26_d5_03_import_ustx_clamps_note_curve_and_tempo_bounds(tmp_path):
    ustx = tmp_path / "bounds.ustx"
    ustx.write_text(
        """
name: Bounds
tempos:
  - position: 0
    bpm: 999.0
  - position: 480
    bpm: 0.1
tracks:
  - singer: ''
    phonemizer: ''
voice_parts:
  - name: Part 1
    track_no: 0
    position: 0
    notes:
      - position: -20
        duration: 480
        tone: 130
        lyric: a
      - position: 480
        duration: 480
        tone: -5
        lyric: b
    curves:
      - abbr: dyn
        xs: [-10, 100]
        ys: [0, 10]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    project = import_ustx(ustx)
    assert project.tempo_map[0].bpm == 360.0
    assert project.tempo_map[1].bpm == 1.0
    notes = project.tracks[0].notes
    assert notes[0].start_ticks == 0 and notes[0].pitch == 127
    assert notes[1].pitch == 0
    dyn = project.tracks[0].automation.dynamic
    assert dyn[0].ticks == 0


def test_w26_d5_04_exporters_use_atomic_writes(tmp_path):
    out = tmp_path / "bin.mid"
    atomic_write_bytes(out, b"MThd\x00\x00\x00\x06")
    assert out.read_bytes() == b"MThd\x00\x00\x00\x06"
    for rel, needle in [
        ("bdf_studio/exporters/svp.py", "atomic_write_text("),
        ("bdf_studio/exporters/ufdata.py", "atomic_write_text("),
        ("bdf_studio/exporters/ustx.py", "atomic_write_text("),
        ("bdf_studio/exporters/midi_lrc.py", "atomic_write_bytes("),
        ("bdf_studio/exporters/vpr.py", "atomic_replace(temp_path, output_path)"),
        ("bdf_studio/exporters/master.py", "atomic_replace(staged, output_path)"),
    ]:
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert needle in src, f"{rel} missing {needle}"


def test_w26_d5_05_ape_delete_uses_chunked_sha256():
    src = inspect.getsource(audio_file_imports.delete_audio_source_and_orphaned_decode_cache)
    assert "read_bytes()" not in src
    assert "_sha256_file(" in src


def test_w26_d5_06_project_save_and_sound_reference_cleanup_on_failure(tmp_path, monkeypatch):
    proj_path = tmp_path / "broken.bdfproj"
    project = Project(title="SaveFail", bpm=120)

    def _boom_fsync(_fd):
        raise OSError("disk full")

    monkeypatch.setattr("os.fsync", _boom_fsync)
    with pytest.raises(OSError, match="disk full"):
        project.save(proj_path)
    assert list(tmp_path.glob("*.tmp")) == []

    ref_src = inspect.getsource(render_service_mod.validate_sound_reference)
    assert "temporary.unlink(missing_ok=True)" in ref_src


def test_w26_d6_01_02_tauri_close_ack_and_subwindow_project_sync():
    lib_rs = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "fn begin_window_close_request(" in lib_rs
    assert "is_window_prompt_acked" in lib_rs
    assert "let Some(double_click) = begin_window_close_request(&shared, &label, effective_dirty) else {" in lib_rs
    assert "let project_changed = existing_project.as_deref() != requested_project.as_deref();" in lib_rs
    assert "if should_navigate_existing_subwindow(port_changed, project_changed, subwindow_dirty) {" in lib_rs
    assert "let subwindow_dirty = is_window_dirty(state.inner(), &label);" in lib_rs


def test_w26_d6_03_soulx_worker_does_not_poison_fp32_on_oom_or_missing_file(tmp_path, monkeypatch):
    class OutOfMemoryError(RuntimeError):
        pass

    for exc_to_raise in (OutOfMemoryError("CUDA out of memory"), FileNotFoundError("prompt.wav missing")):
        cache: dict = {}

        def _make_fail_mod(err: Exception):
            class _FailMod:
                @staticmethod
                def process(_args, _cfg, _model):
                    raise err

            return _FailMod

        fail_mod = _make_fail_mod(exc_to_raise)
        monkeypatch.setattr(
            soulx_worker_mod,
            "_ensure_real_model",
            lambda _p, _op, _c, force_fp32=False, _m=fail_mod: (_m, {}, object(), False, "fp32" if force_fp32 else "bf16", not force_fp32, 1.0),
        )
        with pytest.raises(type(exc_to_raise)):
            soulx_worker_mod._run_real_op(
                {
                    "op": "render_score",
                    "model_path": str(tmp_path / "m.pt"),
                    "config_path": str(tmp_path / "c.yaml"),
                    "prompt_wav_path": str(tmp_path / "p.wav"),
                    "prompt_metadata_path": str(tmp_path / "p.json"),
                    "target_metadata_path": str(tmp_path / "t.json"),
                    "save_dir": str(tmp_path / "out"),
                    "device": "cpu",
                },
                cache=cache,
            )
        assert not cache.get("fallback_fp32_keys")


def test_w26_d6_04_none_stdout_handled_in_separation_and_acestep(tmp_path, monkeypatch):
    src = tmp_path / "mix.wav"
    sf.write(str(src), np.zeros(2400, dtype=np.float32), 24000)

    def _fake_run_none(*_args, **_kwargs):
        return SimpleNamespace(returncode=1, stdout=None, stderr=None)

    monkeypatch.setattr(separation_mod.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(separation_mod, "run_cancellable", _fake_run_none)
    sep = separation_mod.DemucsStemSeparator()
    with pytest.raises(RuntimeError, match="Demucs separation failed"):
        sep.separate(src, tmp_path / "sep_out")

    acestep_src = inspect.getsource(acestep_mod.ACEStepEngine)
    assert '(proc.stdout or "")[-6000:]' in acestep_src


def test_w26_d6_05_soulx_f0_preprocess_stages_input_in_work_dir(tmp_path, monkeypatch):
    user_dir = tmp_path / "user_readonly"
    user_dir.mkdir()
    audio = user_dir / "source.wav"
    sf.write(str(audio), np.zeros(2400, dtype=np.float32), 24000)
    work_dir = tmp_path / "work"
    seen_cmd: list[str] = []

    def _fake_run_checked(cmd, *_args, **_kwargs):
        seen_cmd.extend(cmd)
        np.save(work_dir / "vocal_f0.npy", np.zeros(10, dtype=np.float32))

    monkeypatch.setattr(soulx_mod, "_run_checked", _fake_run_checked)
    monkeypatch.setattr(soulx_mod, "_cache_hit", lambda *_a, **_k: False)
    engine = soulx_mod.SoulXSingerEngine(repo_path=tmp_path)
    engine._extract_f0_with_preprocess(audio, work_dir)
    audio_arg = Path(seen_cmd[seen_cmd.index("--audio_path") + 1])
    assert audio_arg != audio
    assert audio_arg.parent == work_dir
