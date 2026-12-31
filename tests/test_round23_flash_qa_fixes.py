"""Regression tests for Wave 23 Flash QA backend, engine, and Tauri fixes."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from bdf_studio.core.editing import add_effect, update_effect
from bdf_studio.core.models import (
    EffectInstance,
    Note,
    Phoneme,
    Project,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.core.service_discovery import loopback_request_headers
from bdf_studio.engines.diffsinger_phonemes import build_diffsinger_note_sequence

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_w23_d5_01_update_effect_accepts_canonical_and_alias_keys_and_rejects_conflicts():
    project = Project(title="FX Patch Test", bpm=120)
    track = project.add_track(Track(name="Vocal", type=TrackType.VOCAL))

    comp = add_effect(project, "vocal_compressor", track.id)
    updated_comp = update_effect(project, comp.id, {"vocal_compressor": {"threshold_db": -26.0}}, track.id)
    assert updated_comp.vocal_compressor is not None
    assert updated_comp.vocal_compressor.threshold_db == pytest.approx(-26.0)
    with pytest.raises(ValueError, match="cannot pass both"):
        update_effect(
            project,
            comp.id,
            {"vocal_compressor": {"threshold_db": -20.0}, "compressor": {"ratio": 3.0}},
            track.id,
        )

    verb = add_effect(project, "studio_reverb", track.id)
    updated_verb = update_effect(project, verb.id, {"studio_reverb": {"wet_percent": 32.0}}, track.id)
    assert updated_verb.studio_reverb is not None
    assert updated_verb.studio_reverb.wet_percent == pytest.approx(32.0)

    deesser = add_effect(project, "vocal_deesser", track.id)
    updated_deesser = update_effect(project, deesser.id, {"vocal_deesser": {"frequency_hz": 6800.0}}, track.id)
    assert updated_deesser.vocal_deesser is not None
    assert updated_deesser.vocal_deesser.frequency_hz == pytest.approx(6800.0)

    limiter = add_effect(project, "master_limiter", track.id)
    updated_limiter = update_effect(project, limiter.id, {"master_limiter": {"ceiling_db": -1.2}}, track.id)
    assert updated_limiter.master_limiter is not None
    assert updated_limiter.master_limiter.ceiling_db == pytest.approx(-1.2)

    eq = add_effect(project, "eq3", track.id)
    updated_eq = update_effect(project, eq.id, {"eq3": {"mid": {"gain_db": 2.5}}}, track.id)
    assert isinstance(updated_eq, EffectInstance) and updated_eq.eq3 is not None
    assert updated_eq.eq3.mid.gain_db == pytest.approx(2.5)
    with pytest.raises(ValueError, match="cannot pass both"):
        update_effect(project, eq.id, {"eq3": {"low": {"gain_db": 1.0}}, "low": {"gain_db": 2.0}}, track.id)


def test_w23_d5_02_loopback_request_headers_and_callsites(monkeypatch):
    monkeypatch.delenv("BDF_STUDIO_API_TOKEN", raising=False)
    assert loopback_request_headers() == {"Content-Type": "application/json"}

    monkeypatch.setenv("BDF_STUDIO_API_TOKEN", "secret-api-token")
    assert loopback_request_headers() == {
        "Content-Type": "application/json",
        "X-BDF-Studio-Token": "secret-api-token",
    }

    for rel in ("bdf_studio/cli.py", "bdf_studio/mcp_server.py"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert 'headers={"Content-Type": "application/json"}' not in text
        assert text.count("headers=loopback_request_headers()") >= 12


def test_w23_d5_03_async_endpoints_use_to_thread_get_project_and_job_snapshot():
    src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    targets = {
        "predict_vocal_pitch",
        "bake_vocal_predicted_pitch",
        "apply_track_predicted_phonemes",
        "commit_add_layer_candidate",
        "speech_preview_line",
        "import_mixed_arrangement_files_endpoint",
        "import_audio_files_endpoint",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name in targets:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "get_project":
                    raise AssertionError(f"{node.name} still calls synchronous get_project() on line {sub.lineno}")
                if (
                    node.name == "commit_add_layer_candidate"
                    and isinstance(sub, ast.Attribute)
                    and sub.attr == "jobs"
                    and isinstance(sub.value, ast.Name)
                    and sub.value.id == "render_service"
                ):
                    raise AssertionError(f"commit_add_layer_candidate still reads render_service.jobs at line {sub.lineno}")


def test_w23_d6_02_03_soulx_uses_active_vocal_notes_lane_and_plus_melisma():
    src = (REPO_ROOT / "bdf_studio" / "engines" / "soulx.py").read_text(encoding="utf-8")
    assert "raw_notes = track.active_vocal_notes()" in src
    assert 'track.active_vocal_lane("pitch_cents", copy_points=False)' in src
    assert 'note.lyric.strip() not in {"-", "+"}' in src
    assert 'is_continuation = note.lyric.strip() in {"-", "+"}' in src


def test_w23_d6_04_diffsinger_polyphone_runs_include_auto_unlocked_phonemes():
    from bdf_studio.core.phonemes import phonemes_for_text

    class _FakeResources:
        entries_by_lang = {
            "zh": {
                "yin": ["y", "in"],
                "yue": ["ve"],
                "le": ["l", "e"],
            }
        }

        def ensure_language_loaded(self, _lang: str) -> None:
            return None

        def normalize_symbol(self, sym: str, _lang: str) -> str:
            return sym

        def is_vowel(self, sym: str) -> bool:
            return sym in {"in", "ve", "e"}

        def is_glide(self, sym: str) -> bool:
            return sym == "y"

    project = Project(title="Polyphone", bpm=120)
    track = project.add_track(Track(name="Vocal", type=TrackType.VOCAL, language="zh"))
    track.vocal_clips.append(VocalClip(id="vc1", name="VC", start_ticks=0, duration_ticks=1920))
    n1 = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="音", clip_id="vc1")
    n2 = Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="乐", clip_id="vc1")
    # Simulate editor auto-materializing unlocked single-char phonemes
    n1.phonemes = [
        Phoneme(symbol=t.symbol, start_ms=0.0, duration_ms=100.0, is_vowel=t.is_vowel, locked=False)
        for t in phonemes_for_text("音", "zh")
    ]
    n2.phonemes = [
        Phoneme(symbol=t.symbol, start_ms=0.0, duration_ms=100.0, is_vowel=t.is_vowel, locked=False)
        for t in phonemes_for_text("乐", "zh")
    ]
    track.notes.extend([n1, n2])

    seq = build_diffsinger_note_sequence(track.notes, project, "zh", _FakeResources())
    assert len(seq) == 2
    # "音乐" should resolve "乐" as yue (ve) rather than isolated le (l e).
    assert seq[1].phonemes == ["ve"], f"unexpected isolated reading for 乐: {seq[1].phonemes}"


def test_w23_d6_06_acestep_worker_sets_dtype_env_before_init():
    src = (REPO_ROOT / "bdf_studio" / "engines" / "acestep_worker.py").read_text(encoding="utf-8")
    idx_set = src.find('os.environ["ACESTEP_DTYPE"] = forced_dtype')
    idx_init = src.find("dit_handler.initialize_service(")
    assert idx_set != -1 and idx_init != -1 and idx_set < idx_init


def test_w23_d6_01_05_tauri_splash_recovery_and_canonical_open_file_arg():
    src = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "let mut splash_url: Option<tauri::Url> = None;" in src
    assert "recovery_url" in src and "main_win.navigate(recovery_url)" in src
    assert "fn normalize_open_file_os_arg(raw: &std::ffi::OsStr) -> Option<String>" in src
    assert "fs::canonicalize(path)" in src
    assert "strip_windows_verbatim_prefix(resolved)" in src
