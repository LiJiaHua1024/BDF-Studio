from __future__ import annotations

import dataclasses
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
import zipfile
from collections import deque
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import mido
import numpy as np
import pytest
import soundfile as sf
import yaml

from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.models import (
    EffectInstance,
    ExternalPluginSettings,
    MidiControlPoint,
    Note,
    Project,
    Track,
    TrackType,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines import _acestep_runner as runner_mod
from bdf_studio.engines import acestep as acestep_mod
from bdf_studio.engines import acestep_worker as ace_worker_mod
from bdf_studio.engines import diffsinger as ds_mod
from bdf_studio.engines import diffsinger_phonemes as dp_mod
from bdf_studio.engines import downloader as downloader_mod
from bdf_studio.engines import fluidsynth as fluidsynth_mod
from bdf_studio.engines import plugins as plugins_mod
from bdf_studio.engines import soulx as soulx_mod
from bdf_studio.engines.acemusic_flash import (
    AceMusicFlashClient,
    FlashRequestError,
    FlashUnavailableError,
    _http_client,
    import_flash_session_to_project,
)
from bdf_studio.engines.acestep import ACEStepEngine, composite_repaint_output
from bdf_studio.engines.acestep_worker import (
    AceStepWorkerManager,
    _looks_like_nan_or_overflow_error,
    resolve_acestep_precision,
)
from bdf_studio.engines.base import EngineUnavailable
from bdf_studio.engines.diffsinger import DiffSingerEngine
from bdf_studio.engines.diffsinger_phonemes import (
    build_diffsinger_note_sequence,
    load_voicebank_phoneme_resources,
    resolve_note_diffsinger_phonemes,
)
from bdf_studio.engines.midi_ddsp import MidiDDSPEngine
from bdf_studio.engines.processes import (
    CancellationToken,
    JobCancelled,
    run_cancellable,
)
from bdf_studio.engines.separation import DemucsStemSeparator
from bdf_studio.engines.soulx import (
    SoulXSingerEngine,
    _valid_f0_cache,
    prepare_normalized_reference,
)
from bdf_studio.engines.soulx_worker import SoulXWorkerManager
from bdf_studio.engines.speech import PiperSpeechEngine
from bdf_studio.engines.vram import VRAMManager


def _write_tone_wav(path: Path, *, seconds: float = 0.4, sr: int = 48000, amp: float = 0.2, freq: float = 220.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = max(64, int(round(seconds * sr)))
    t = np.arange(frames, dtype=np.float32) / float(sr)
    wave = (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    stereo = np.stack([wave, wave], axis=1)
    sf.write(str(path), stereo, sr, subtype="PCM_24")
    return path


def _make_minimal_ds_bank(root: Path, *, name: str = "Singer") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "character.yaml").write_text(yaml.safe_dump({"name": name}), encoding="utf-8")
    (root / "phonemes.json").write_text(
        json.dumps({"SP": 0, "AP": 1, "zh/n": 2, "zh/a": 3, "zh/b": 4, "zh/o": 5, "yue/h": 6, "yue/ou": 7}),
        encoding="utf-8",
    )
    (root / "languages.json").write_text(json.dumps({"zh": 1, "yue": 2}), encoding="utf-8")
    (root / "dsdict-zh.yaml").write_text(
        yaml.safe_dump({
            "symbols": [
                {"symbol": "zh/n", "type": "stop"},
                {"symbol": "zh/a", "type": "vowel"},
                {"symbol": "zh/b", "type": "stop"},
                {"symbol": "zh/o", "type": "vowel"},
            ],
            "entries": [
                {"grapheme": "na", "phonemes": ["zh/n", "zh/a"]},
                {"grapheme": "bo", "phonemes": ["zh/b", "zh/o"]},
            ],
        }),
        encoding="utf-8",
    )
    for model_file in ("acoustic.onnx", "linguistic.onnx", "dur.onnx", "pitch.onnx", "variance.onnx"):
        (root / model_file).write_bytes(b"ONNX")
    (root / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "acoustic.onnx",
            "linguistic": "linguistic.onnx",
            "dur": "dur.onnx",
            "pitch": "pitch.onnx",
            "variance": "variance.onnx",
            "phonemes": "phonemes.json",
            "languages": "languages.json",
            "hidden_size": 8,
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 64,
            "mel_base": "e",
            "use_continuous_acceleration": True,
            "predict_dur": True,
        }),
        encoding="utf-8",
    )
    return root


def _make_vocoder_dir(root: Path, *, name: str = "VocOK") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "model.onnx").write_bytes(b"VOC")
    (root / "vocoder.yaml").write_text(
        yaml.safe_dump({
            "name": name,
            "model": "model.onnx",
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 64,
            "mel_base": "e",
        }),
        encoding="utf-8",
    )
    return root


# ---------------------------------------------------------------------------
# DiffSinger Library: LIB-01, LIB-02, LIB-03, LIB-04, LIB-05
# ---------------------------------------------------------------------------


def test_lib01_malformed_configs_skipped_and_failed_import_cleaned(tmp_path: Path):
    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    _make_minimal_ds_bank(lib.voicebanks_dir / "GoodBank", name="GoodBank")
    bad_helper = lib.voicebanks_dir / "BrokenHelper"
    _make_minimal_ds_bank(bad_helper, name="BrokenHelper")
    (bad_helper / "dsdur").mkdir()
    (bad_helper / "dsdur" / "dsconfig.yaml").write_text("bad: [unclosed\n", encoding="utf-8")
    bad_primary = lib.voicebanks_dir / "BrokenPrimary"
    bad_primary.mkdir()
    (bad_primary / "dsconfig.yaml").write_text("acoustic: [broken\n", encoding="utf-8")

    banks = lib.list_voicebanks()
    names = {b.name for b in banks}
    assert "GoodBank" in names
    assert "BrokenHelper" in names  # helper failure recorded as warning, does not crash listing
    broken_helper_vb = next(b for b in banks if b.name == "BrokenHelper")
    assert any("dsdur/dsconfig.yaml" in w for w in broken_helper_vb.warnings)

    _make_vocoder_dir(lib.vocoders_dir / "GoodVoc", name="GoodVoc")
    bad_voc = lib.vocoders_dir / "BadVoc"
    bad_voc.mkdir()
    (bad_voc / "vocoder.yaml").write_text("name: [unclosed\n", encoding="utf-8")
    vocs = lib.list_vocoders()
    assert [v.name for v in vocs] == ["GoodVoc"]

    # Failed import cleans up copied package directory
    bad_src = tmp_path / "bad_import_pkg"
    bad_src.mkdir()
    (bad_src / "dsconfig.yaml").write_text("acoustic: [unclosed\n", encoding="utf-8")
    before_entries = set(p.name for p in lib.voicebanks_dir.iterdir())
    with pytest.raises(ValueError, match="Invalid DiffSinger|invalid YAML"):
        lib.import_path(bad_src)
    assert set(p.name for p in lib.voicebanks_dir.iterdir()) == before_entries

    bad_voc_zip = tmp_path / "bad_voc.zip"
    with zipfile.ZipFile(bad_voc_zip, "w") as zf:
        zf.writestr("vocoder.yaml", "sample_rate: not_an_int\n")
    before_vocs = set(p.name for p in lib.vocoders_dir.iterdir())
    with pytest.raises(ValueError, match="Invalid vocoder"):
        lib.import_path(bad_voc_zip)
    assert set(p.name for p in lib.vocoders_dir.iterdir()) == before_vocs


def test_lib02_delete_nested_voicebank_preserves_siblings_and_bundled_vocoder(tmp_path: Path):
    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    multi = lib.voicebanks_dir / "MultiPkg"
    _make_minimal_ds_bank(multi / "VoiceA", name="VoiceA")
    _make_minimal_ds_bank(multi / "VoiceB", name="VoiceB")
    _make_vocoder_dir(multi / "dsvocoder", name="BundledVoc")

    assert lib.delete_voicebank("MultiPkg/VoiceA") is True
    assert not (multi / "VoiceA").exists()
    assert (multi / "VoiceB").is_dir()
    assert (multi / "dsvocoder").is_dir()
    assert [vb.id for vb in lib.list_voicebanks()] == ["MultiPkg/VoiceB"]

    # Deleting second voice still keeps MultiPkg because bundled vocoder remains
    assert lib.delete_voicebank("MultiPkg/VoiceB") is True
    assert not (multi / "VoiceB").exists()
    assert (multi / "dsvocoder" / "vocoder.yaml").is_file()

    # Package without shared vocoder cleans up empty parent once last sibling is deleted
    two = lib.voicebanks_dir / "TwoOnly"
    _make_minimal_ds_bank(two / "V1", name="V1")
    _make_minimal_ds_bank(two / "V2", name="V2")
    assert lib.delete_voicebank("TwoOnly/V1") is True
    assert (two / "V2").is_dir()
    assert lib.delete_voicebank("TwoOnly/V2") is True
    assert not two.exists()


def test_lib03_04_05_path_escape_ancestor_import_and_languages_fallback(tmp_path: Path):
    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_onnx = outside / "secret.onnx"
    secret_onnx.write_bytes(b"SECRET")
    secret_emb = outside / "secret.emb"
    secret_emb.write_bytes(b"\x00" * 16)
    secret_langs = outside / "langs.json"
    secret_langs.write_text(json.dumps({"xx": 9}), encoding="utf-8")

    # LIB-03: Reject ../ escapes and external absolute paths in dsconfig & vocoder
    esc_bank = lib.voicebanks_dir / "EscapeBank"
    esc_bank.mkdir()
    (esc_bank / "phonemes.json").write_text(json.dumps({"SP": 0}), encoding="utf-8")
    (esc_bank / "languages.json").write_text(json.dumps({"ja": 1}), encoding="utf-8")
    (esc_bank / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": str(secret_onnx),
            "phonemes": "phonemes.json",
            "languages": "../../outside/langs.json",
            "speakers": ["../../outside/secret"],
            "dur": "../OtherBank/dur.onnx",
            "vocoder": "../../outside",
        }),
        encoding="utf-8",
    )
    vb = lib.get_voicebank("EscapeBank")
    assert vb.acoustic_path == ""
    assert vb.ready is False
    assert vb.speaker_emb_paths == []
    assert vb.dur_path == ""
    assert vb.bundled_vocoder_id is None
    # LIB-05: Missing/rejected custom languages ref fell back to languages.json
    assert "ja" in vb.languages and "xx" not in vb.languages

    # LIB-05: Non-existent relative languages path also falls back to languages.json
    miss_lang_bank = lib.voicebanks_dir / "MissLangBank"
    _make_minimal_ds_bank(miss_lang_bank, name="MissLangBank")
    (miss_lang_bank / "languages.json").write_text(json.dumps({"en": 1}), encoding="utf-8")
    (miss_lang_bank / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "acoustic.onnx",
            "phonemes": "phonemes.json",
            "languages": "does_not_exist.json",
        }),
        encoding="utf-8",
    )
    assert "en" in lib.get_voicebank("MissLangBank").languages

    # LIB-03: Vocoder cannot reference external model via ../ or absolute path
    esc_voc = lib.vocoders_dir / "EscVoc"
    esc_voc.mkdir()
    (esc_voc / "vocoder.yaml").write_text(
        yaml.safe_dump({"name": "EscVoc", "model": "../../outside/secret.onnx"}),
        encoding="utf-8",
    )
    assert all(v.name != "EscVoc" for v in lib.list_vocoders())

    # LIB-04: Importing library root or ancestor refuses recursive copy
    with pytest.raises(ValueError, match="recursive"):
        lib.import_path(lib.voicebanks_dir)
    with pytest.raises(ValueError, match="recursive"):
        lib.import_path(tmp_path / "data")


# ---------------------------------------------------------------------------
# DiffSinger Engine & Phonemes: ENG-02..05, PH-02/05/07/08
# ---------------------------------------------------------------------------


def test_ph02_05_07_08_melisma_plus_yue_cache_invalidation_and_bom(tmp_path: Path):
    dp_mod._RESOURCES_CACHE.clear()
    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    vb_dir = lib.voicebanks_dir / "BomYueBank"
    vb_dir.mkdir(parents=True)
    (vb_dir / "character.yaml").write_text(yaml.safe_dump({"name": "BomYueBank"}), encoding="utf-8")
    (vb_dir / "acoustic.onnx").write_bytes(b"ONNX")
    # PH-08: UTF-8 BOM on phonemes.json, languages.json, dsdict.yaml
    (vb_dir / "phonemes.json").write_bytes(
        ("\ufeff" + json.dumps({"SP": 0, "AP": 1, "yue/h": 2, "yue/ou": 3, "zh/n": 4, "zh/a": 5})).encode("utf-8")
    )
    (vb_dir / "languages.json").write_bytes(("\ufeff" + json.dumps({"yue": 1, "zh": 2})).encode("utf-8"))
    (vb_dir / "dsdict.yaml").write_bytes(
        (
            "\ufeffsymbols:\n"
            "  - symbol: yue/h\n"
            "    type: stop\n"
            "  - symbol: yue/ou\n"
            "    type: vowel\n"
            "entries:\n"
            "  - grapheme: hou2\n"
            "    phonemes:\n"
            "      - yue/h\n"
            "      - yue/ou\n"
            "  - grapheme: na\n"
            "    phonemes:\n"
            "      - zh/n\n"
            "      - zh/a\n"
        ).encode("utf-8")
    )
    (vb_dir / "dsconfig.yaml").write_text(
        yaml.safe_dump({"acoustic": "acoustic.onnx", "phonemes": "phonemes.json", "languages": "languages.json"}),
        encoding="utf-8",
    )

    vb = lib.get_voicebank("BomYueBank")
    res1 = load_voicebank_phoneme_resources(vb)
    assert res1.phoneme_to_id["SP"] == 0
    assert res1.language_to_id == {"yue": 1, "zh": 2}

    # PH-05: Cantonese resolves via default dsdict.yaml fallback
    yue_phones, is_rest = resolve_note_diffsinger_phonemes(
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="好"),
        "yue",
        res1,
    )
    assert not is_rest and yue_phones == ["yue/h", "yue/ou"]

    # PH-02: '+' melisma works cleanly and leading '+' raises PhonemeError
    proj = Project(bpm=120, ppq=480)
    seq = build_diffsinger_note_sequence(
        [
            Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="好"),
            Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="+"),
        ],
        proj,
        "yue",
        res1,
    )
    assert len(seq) == 2 and seq[1].is_extension is True and seq[1].phonemes == ["yue/ou"]
    with pytest.raises(Exception, match="melisma continuation"):
        build_diffsinger_note_sequence([Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="+")], proj, "yue", res1)

    # PH-07: Mutating languages.json / dsdict invalidates cache and evicts stale entry
    cache_len_before = len(dp_mod._RESOURCES_CACHE)
    (vb_dir / "languages.json").write_text(json.dumps({"yue": 9, "zh": 2, "ja": 3}), encoding="utf-8")
    os.utime(vb_dir / "languages.json", ns=(time.time_ns() + 10_000_000, time.time_ns() + 10_000_000))
    res2 = load_voicebank_phoneme_resources(vb)
    assert res2 is not res1
    assert res2.language_to_id["yue"] == 9
    assert len(dp_mod._RESOURCES_CACHE) == cache_len_before  # stale entry evicted

    # phonemes.txt BOM also stripped cleanly
    ptxt = tmp_path / "phonemes.txt"
    ptxt.write_bytes(("\ufeffSP\nAP\n").encode("utf-8"))
    assert dp_mod._load_phonemes_table(ptxt) == {"SP": 0, "AP": 1}


def test_eng02_03_04_05_diffsinger_cache_trt_fp32_and_word_div(tmp_path: Path, monkeypatch):
    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    vb_dir = _make_minimal_ds_bank(lib.voicebanks_dir / "EngBank", name="EngBank")
    _make_vocoder_dir(vb_dir / "vocoder", name="EngVoc")
    (vb_dir / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "acoustic.onnx",
            "linguistic": "linguistic.onnx",
            "dur": "dur.onnx",
            "pitch": "pitch.onnx",
            "variance": "variance.onnx",
            "vocoder": "vocoder",
            "phonemes": "phonemes.json",
            "languages": "languages.json",
            "hidden_size": 8,
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 64,
            "mel_base": "e",
            "use_continuous_acceleration": True,
            "predict_dur": True,
        }),
        encoding="utf-8",
    )

    recorded_word_divs: list[list[int]] = []
    session_inits: list[tuple[str, Any]] = []

    class _FakeMeta:
        def __init__(self, name: str, shape=None):
            self.name = name
            self.shape = shape or [1, "T"]

    class _FakeSess:
        def __init__(self, path: str, providers: Any):
            self.path = Path(path).name
            self._providers = providers

        def get_providers(self):
            return ["TensorrtExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]

        def get_inputs(self):
            if "linguistic" in self.path:
                return [_FakeMeta("tokens"), _FakeMeta("word_div"), _FakeMeta("word_dur"), _FakeMeta("ph_dur"), _FakeMeta("languages")]
            if "dur" in self.path:
                return [_FakeMeta("encoder_out"), _FakeMeta("x_masks"), _FakeMeta("ph_midi"), _FakeMeta("word_div"), _FakeMeta("word_dur")]
            if "pitch" in self.path:
                return [_FakeMeta("encoder_out"), _FakeMeta("ph_dur"), _FakeMeta("note_midi"), _FakeMeta("note_dur"), _FakeMeta("pitch"), _FakeMeta("retake"), _FakeMeta("steps"), _FakeMeta("depth")]
            if "variance" in self.path:
                return [_FakeMeta("encoder_out"), _FakeMeta("ph_dur"), _FakeMeta("pitch")]
            if "acoustic" in self.path:
                return [_FakeMeta("tokens"), _FakeMeta("durations"), _FakeMeta("f0"), _FakeMeta("languages"), _FakeMeta("steps"), _FakeMeta("depth")]
            return [_FakeMeta("mel"), _FakeMeta("f0")]

        def get_outputs(self):
            if "linguistic" in self.path:
                return [_FakeMeta("encoder_out"), _FakeMeta("x_masks")]
            if "dur" in self.path:
                return [_FakeMeta("ph_dur_pred")]
            if "pitch" in self.path:
                return [_FakeMeta("pitch_pred")]
            if "variance" in self.path:
                return []
            if "acoustic" in self.path:
                return [_FakeMeta("mel")]
            return [_FakeMeta("waveform")]

        def run(self, _out, feeds):
            if "linguistic" in self.path:
                if "word_div" in feeds:
                    recorded_word_divs.append(feeds["word_div"][0].tolist())
                t = feeds["tokens"].shape[1]
                return [np.zeros((1, t, 8), dtype=np.float32), np.ones((1, t), dtype=bool)]
            if "dur" in self.path:
                t = feeds["encoder_out"].shape[1]
                return [np.ones((1, t), dtype=np.float32)]
            if "pitch" in self.path:
                total = int(np.sum(feeds["ph_dur"]))
                return [np.full((1, total), 60.0, dtype=np.float32)]
            if "acoustic" in self.path:
                total = int(np.sum(feeds["durations"]))
                return [np.zeros((1, total, 64), dtype=np.float32)]
            if "variance" in self.path:
                return []
            total = feeds["f0"].shape[1]
            n_samples = total * 512
            t = np.arange(n_samples, dtype=np.float32) / 44100.0
            return [(0.15 * np.sin(2.0 * np.pi * 220.0 * t))[None, :]]

    def _fake_session_factory(path, sess_options=None, providers=None):
        session_inits.append((Path(path).name, providers))
        return _FakeSess(path, providers)

    monkeypatch.setattr(ds_mod.ort, "get_available_providers", lambda: ["TensorrtExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"])
    monkeypatch.setattr(ds_mod.ort, "InferenceSession", _fake_session_factory)
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PROVIDER", "cuda")
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_TRT", "1")
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PRECISION", "fp16")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")

    engine = DiffSingerEngine(library=lib, force_cpu=False)

    # ENG-03 + ENG-04: TRT session cache hits and precision_override="fp32" disables trt_fp16_enable
    s1 = engine._get_session(vb_dir / "acoustic.onnx")
    s2 = engine._get_session(vb_dir / "acoustic.onnx")
    assert s1 is s2
    assert len(session_inits) == 1
    assert session_inits[0][1][0][0] == "TensorrtExecutionProvider"
    assert session_inits[0][1][0][1]["trt_fp16_enable"] is True

    engine._get_session(vb_dir / "vocoder" / "model.onnx", precision_override="fp32")
    assert session_inits[1][1][0][0] == "TensorrtExecutionProvider"
    assert session_inits[1][1][0][1]["trt_fp16_enable"] is False

    # ENG-02 + ENG-05: Phrase cache hit re-anchors phoneme_timings; internal SP gap excluded from word_div
    engine_cpu = DiffSingerEngine(library=lib, force_cpu=True)
    proj = Project(bpm=120, ppq=480)
    track = Track(name="DS", type=TrackType.VOCAL, language="zh", vocal_engine="diffsinger")
    n1 = Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="那")
    n2 = Note(start_ticks=1080, duration_ticks=480, pitch=62, lyric="波")  # internal SP gap 125ms (<250ms split threshold)
    # Second identical phrase starting later at tick 4800
    n3 = Note(start_ticks=4800, duration_ticks=480, pitch=60, lyric="那")
    n4 = Note(start_ticks=5400, duration_ticks=480, pitch=62, lyric="波")
    for n in (n1, n2, n3, n4):
        track.add_note(n)
    proj.add_track(track)

    res = engine_cpu.synthesize(proj, track, tmp_path / "ds_out.wav")
    assert res.stage_timings_ms["phrase_cache_hits"] == 1.0
    # ENG-05: [SP_head, zh/n, zh/a, SP_gap, zh/b, zh/o, SP_tail] with standalone internal SP -> [2, 1, 2, 1, 1]
    assert recorded_word_divs[0] == [2, 1, 2, 1, 1]
    # ENG-02: Second phrase phoneme_timings must reference n3/n4 IDs and later start_ms (~2400ms+)
    p2_timings = [t for t in res.phoneme_timings if t["note_id"] in {n3.id, n4.id}]
    assert len(p2_timings) == 4
    assert min(t["start_ms"] for t in p2_timings) > 2000.0
    assert all(t["note_id"] not in {n1.id, n2.id} for t in p2_timings)


# ---------------------------------------------------------------------------
# ACE Music Flash: ENGINE-GPU-01, 09, 10, 11, 12, 13, 14
# ---------------------------------------------------------------------------


def test_flash_loopback_proxy_session_validation_wake_shutdown_wait_import(tmp_path: Path, monkeypatch):
    # ENGINE-GPU-01: Loopback clients disable trust_env while non-loopback retains it
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    for url in ("http://127.0.0.1:23765", "http://localhost:23765", "http://[::1]:23765"):
        with _http_client(url) as client:
            assert client._trust_env is False
    with _http_client("https://flash.example.com") as remote_client:
        assert remote_client._trust_env is True

    # ENGINE-GPU-12: Unsafe session_id values rejected across methods
    flash = AceMusicFlashClient(base_url="http://127.0.0.1:23765")
    for bad_sid in ("", "../admin", "abc/def", "sid?query=1", "sid#frag", ".."):
        with pytest.raises(FlashRequestError, match="session id"):
            flash.get_session(bad_sid)
        with pytest.raises(FlashRequestError, match="session id"):
            flash.poll_events(bad_sid)
        with pytest.raises(FlashRequestError, match="session id"):
            flash.fetch_pcm(bad_sid, 0, 100)
        with pytest.raises(FlashRequestError, match="session id"):
            flash.download_audio(bad_sid, tmp_path / "x.wav")
        with pytest.raises(FlashRequestError, match="session id"):
            flash.control_session(bad_sid, "stop")

    # ENGINE-GPU-11: wake() must NOT evict VRAM when Flash daemon is offline
    evicted: list[str] = []
    vram = VRAMManager()
    vram.register_eviction_hook("soulx-singer", lambda: evicted.append("soulx"))
    monkeypatch.setattr(flash, "status", lambda force=False: {"available": False, "readiness": "offline", "error": "down"})
    monkeypatch.setattr(flash, "discover", lambda force=False: None)
    with pytest.raises(FlashUnavailableError):
        flash.wake(vram=vram)
    assert evicted == []

    # ENGINE-GPU-09: shutdown_service() reports released=False when daemon remains ready
    monkeypatch.setattr(flash, "discover", lambda force=False: "http://127.0.0.1:23765")
    monkeypatch.setattr(flash, "status", lambda force=False: {"available": True, "readiness": "ready"})

    class _OkClient:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def post(self, url, json=None):
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr("bdf_studio.engines.acemusic_flash._http_client", lambda *a, **kw: _OkClient())
    res_shut = flash.shutdown_service(timeout_s=0.2)
    assert res_shut["ok"] is False and res_shut["released"] is False

    # ENGINE-GPU-13: 3xx redirect HTTP responses rejected for PCM and WAV download
    class _RedirectClient:
        def __init__(self, *args, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def get(self, url, params=None):
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:9999/evil"})
        def stream(self, method, url):
            return self
        @property
        def status_code(self):
            return 302
        def iter_bytes(self):
            yield b"redirect html"

    monkeypatch.setattr("bdf_studio.engines.acemusic_flash._http_client", lambda *a, **kw: _RedirectClient())
    with pytest.raises(FlashUnavailableError, match="unexpected status"):
        flash.fetch_pcm("valid_sid_1", 0, 100)
    with pytest.raises(FlashUnavailableError, match="unexpected status"):
        flash.download_audio("valid_sid_1", tmp_path / "redir.wav")
    assert not (tmp_path / "redir.wav").exists()

    # ENGINE-GPU-10: wait_and_download stops running session on timeout or polling error
    stopped_sids: list[str] = []
    monkeypatch.setattr(flash, "control_session", lambda sid, action: stopped_sids.append(f"{sid}:{action}") or {"ok": True})
    monkeypatch.setattr(flash, "poll_events", lambda sid, since=0: {"status": "running", "events": []})
    with pytest.raises(FlashUnavailableError, match="timed out"):
        flash.wait_and_download("sess_timeout", tmp_path / "to.wav", timeout_s=0.05, poll_interval_s=0.01)
    assert stopped_sids == ["sess_timeout:stop"]

    stopped_sids.clear()
    monkeypatch.setattr(flash, "poll_events", lambda sid, since=0: (_ for _ in ()).throw(FlashUnavailableError("poll err")))
    with pytest.raises(FlashUnavailableError, match="poll err"):
        flash.wait_and_download("sess_err", tmp_path / "err.wav", timeout_s=1.0)
    assert stopped_sids == ["sess_err:stop"]

    # ENGINE-GPU-14: Post-save separation job failure must NOT delete persisted clip audio
    store = ProjectStore(tmp_path / "projects")
    proj = store.create("Flash Import Persist")
    uploads = tmp_path / "uploads"

    def _fake_download(_sid, dest: Path, fmt="wav"):
        return _write_tone_wav(dest, seconds=0.3, sr=48000)

    monkeypatch.setattr(flash, "download_audio", _fake_download)

    class _FailingRenderService:
        def create_job(self, *args, **kwargs):
            raise RuntimeError("queue failure after save")

    with pytest.raises(RuntimeError, match="queue failure"):
        import_flash_session_to_project(
            flash,
            store,
            _FailingRenderService(),
            proj.id,
            "flashsess_keep",
            uploads,
            split_stems=True,
        )
    persisted = store.get(proj.id)
    flash_clips = [c for tr in persisted.tracks for c in tr.clips]
    assert len(flash_clips) == 1
    assert Path(flash_clips[0].path).is_file()


# ---------------------------------------------------------------------------
# ACE-Step & Workers: ENGINE-GPU-02, 03, 04, 05, 06, 15, 16, CHILD-SOULX-01
# ---------------------------------------------------------------------------


def test_gpu02_acestep_repaint_no_prefit_and_preserves_source_tail(tmp_path: Path):
    repo = tmp_path / "ACE-Step-1.5"
    (repo / "acestep").mkdir(parents=True)
    (repo / "cli.py").write_text("# stub\n", encoding="utf-8")
    (repo / "acestep" / "inference.py").write_text("# stub\n", encoding="utf-8")

    src_wav = _write_tone_wav(tmp_path / "source.wav", seconds=1.0, sr=1000, amp=0.25)
    bad_len_wav = _write_tone_wav(tmp_path / "wrong_len.wav", seconds=2.0, sr=1000, amp=0.25)

    vram_stub = VRAMManager()
    vram_stub.available_gb = lambda: 12.0
    engine = ACEStepEngine(repo_path=repo, device="cpu", warm_worker=True, vram=vram_stub)
    engine._worker.request = lambda *_a, **_kw: {"ok": True, "output_path": str(bad_len_wav), "stage_timings_ms": {}}
    engine._worker.finish_activity = lambda: None

    # Because pre-fit is skipped for repaint, wrong-duration model output triggers the timing guard
    with pytest.raises(EngineUnavailable, match="does not match"):
        engine.repaint(src_wav, tmp_path / "repainted.wav", 0.2, 0.5, "brighter guitar")

    # Small frame mismatch within tolerance preserves source length and source tail (no silence overwrite)
    sr = 1000
    t_src = np.arange(1000, dtype=np.float64) / sr
    src_arr = np.column_stack([0.3 * np.sin(2 * np.pi * 12 * t_src)] * 2)
    gen_arr = np.column_stack([0.5 * np.cos(2 * np.pi * 15 * t_src[:995])] * 2)
    s_path = tmp_path / "s_tail.wav"
    g_path = tmp_path / "g_short.wav"
    sf.write(str(s_path), src_arr, sr, subtype="PCM_24")
    sf.write(str(g_path), gen_arr, sr, subtype="PCM_24")

    composite_repaint_output(g_path, s_path, 0.2, 0.5, fade_seconds=0.05)
    out_arr, _ = sf.read(str(g_path), always_2d=True)
    assert out_arr.shape[0] == 1000
    assert np.allclose(out_arr[990:], src_arr[990:], atol=1e-4)


def test_gpu03_and_child_soulx01_worker_unload_serialized_with_inflight(tmp_path: Path, monkeypatch):
    class _PipeWriter:
        def __init__(self, on_line):
            self._buf = ""
            self._on_line = on_line
            self.closed = False

        def write(self, data: str) -> int:
            self._buf += data
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                if line.strip():
                    self._on_line(line)
            return len(data)

        def flush(self) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    class _PipeReader:
        def __init__(self, out_q: queue.Queue):
            self._q = out_q
            self.closed = False

        def readline(self) -> str:
            if self.closed:
                return ""
            item = self._q.get()
            return "" if item is None else item

        def close(self) -> None:
            self.closed = True
            self._q.put(None)

    def _make_fake_proc(started_ev: threading.Event, release_ev: threading.Event, ok_reply: dict[str, Any]):
        out_q: queue.Queue = queue.Queue()
        exit_ev = threading.Event()
        state = {"rc": None, "shutdowns": 0}

        def _handle_line(line: str) -> None:
            msg = json.loads(line)
            op = msg.get("op")
            if op == "shutdown":
                state["shutdowns"] += 1
                out_q.put(json.dumps({"ok": True, "op": "shutdown"}) + "\n")
                out_q.put(None)
                state["rc"] = 0
                exit_ev.set()
                return

            def _worker_job() -> None:
                started_ev.set()
                release_ev.wait(timeout=10.0)
                out_q.put(json.dumps(ok_reply) + "\n")

            threading.Thread(target=_worker_job, daemon=True).start()

        class _FakeProc:
            pid = 424242
            stdin = _PipeWriter(_handle_line)
            stdout = _PipeReader(out_q)
            stderr = io.StringIO("")

            def poll(self):
                return state["rc"]

            def wait(self, timeout=None):
                if not exit_ev.wait(timeout=timeout):
                    raise subprocess.TimeoutExpired(["fake-worker"], timeout or 0)
                return state["rc"]

            def terminate(self):
                state["rc"] = -15
                out_q.put(None)
                exit_ev.set()

            def kill(self):
                state["rc"] = -9
                out_q.put(None)
                exit_ev.set()

        return _FakeProc(), state

    # ACE-Step worker serialization + stale idle timer guard
    repo = tmp_path / "ACE-Step-1.5"
    repo.mkdir()
    mgr = AceStepWorkerManager(repo, device="cpu", idle_timeout_s=0.1)
    ace_started = threading.Event()
    ace_release = threading.Event()
    ace_wav = _write_tone_wav(tmp_path / "ace_out" / "gen.wav", seconds=0.2)
    ace_proc, ace_state = _make_fake_proc(
        ace_started,
        ace_release,
        {
            "ok": True,
            "output_path": str(ace_wav),
            "output_paths": [str(ace_wav)],
            "warm_hit": False,
            "model_config": "acestep-v15-turbo",
            "precision": "fp32",
            "precision_fallback": "",
            "offload_mode": "none",
            "stage_timings_ms": {"load_ms": 1.0, "generate_ms": 2.0},
        },
    )

    def _spawn_ace():
        mgr._proc = ace_proc
        mgr._model_config = None
        mgr._last_offload_mode = None
        mgr._stderr_tail = deque(maxlen=50)
        return ace_proc

    monkeypatch.setattr(mgr, "_spawn_locked", _spawn_ace)
    try:
        results: list[dict] = []
        errors: list[BaseException] = []

        def _run_req():
            try:
                results.append(
                    mgr.request({"op": "generate", "config": {"task_type": "text2music", "device": "cpu", "duration": 0.5, "save_dir": str(tmp_path / "ace_out")}})
                )
            except BaseException as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_run_req)
        t1.start()
        assert ace_started.wait(timeout=5.0)
        # Fire stale idle callback and concurrent unload while request is in-flight
        stale_gen = mgr._idle_generation - 1
        mgr._on_idle_timeout(stale_gen)
        assert mgr.is_alive()

        t_unload = threading.Thread(target=mgr.unload)
        t_unload.start()
        time.sleep(0.05)
        # unload must wait on _request_lock until in-flight request completes
        assert t_unload.is_alive()
        assert ace_state["shutdowns"] == 0

        ace_release.set()
        t1.join(timeout=5.0)
        t_unload.join(timeout=5.0)
        assert not errors
        assert len(results) == 1 and results[0]["ok"] is True
        assert ace_state["shutdowns"] == 1
        assert mgr.is_alive() is False
    finally:
        ace_release.set()
        mgr.unload()

    # SoulX worker serialization + stale idle timer guard (CHILD-SOULX-01)
    sx_repo = tmp_path / "SoulX-Singer"
    sx_repo.mkdir()
    meta_path = tmp_path / "target_meta.json"
    meta_path.write_text(json.dumps([{"time": [0, 600], "note_pitch": "60"}]), encoding="utf-8")
    sx_mgr = SoulXWorkerManager(sx_repo, device="cpu", idle_timeout_s=0.1)
    sx_started = threading.Event()
    sx_release = threading.Event()
    sx_wav = _write_tone_wav(tmp_path / "sx_out" / "gen.wav", seconds=0.2)
    sx_proc, sx_state = _make_fake_proc(
        sx_started,
        sx_release,
        {
            "ok": True,
            "mode": "svs",
            "output_path": str(sx_wav),
            "warm_hit": False,
            "precision": "fp32",
            "precision_fallback": "",
            "stage_timings_ms": {"load_ms": 1.0, "generate_ms": 2.0},
        },
    )

    def _spawn_sx():
        sx_mgr._proc = sx_proc
        sx_mgr._current_mode = None
        sx_mgr._model_path = None
        sx_mgr._stderr_tail = deque(maxlen=50)
        return sx_proc

    monkeypatch.setattr(sx_mgr, "_spawn_locked", _spawn_sx)
    try:
        sx_results: list[dict] = []
        sx_errors: list[BaseException] = []

        def _run_sx():
            try:
                sx_results.append(
                    sx_mgr.request({
                        "op": "render_score",
                        "repo": str(sx_repo),
                        "model_path": "m.pt",
                        "config_path": "c.yaml",
                        "device": "cpu",
                        "target_metadata_path": str(meta_path),
                        "save_dir": str(tmp_path / "sx_out"),
                    })
                )
            except BaseException as exc:
                sx_errors.append(exc)

        t1 = threading.Thread(target=_run_sx)
        t1.start()
        assert sx_started.wait(timeout=5.0)
        sx_mgr._on_idle_timeout(sx_mgr._idle_generation - 1)
        assert sx_mgr.is_alive()

        t_unload = threading.Thread(target=sx_mgr.unload)
        t_unload.start()
        time.sleep(0.05)
        assert t_unload.is_alive()
        assert sx_state["shutdowns"] == 0

        sx_release.set()
        t1.join(timeout=5.0)
        t_unload.join(timeout=5.0)
        assert not sx_errors
        assert len(sx_results) == 1 and sx_results[0]["ok"] is True
        assert sx_state["shutdowns"] == 1
        assert sx_mgr.is_alive() is False
    finally:
        sx_release.set()
        sx_mgr.unload()


def test_gpu04_05_06_15_16_acestep_runner_worker_sticky_fp32_and_precision(tmp_path: Path, monkeypatch):
    # ENGINE-GPU-16: word-boundary NaN/overflow regex
    assert _looks_like_nan_or_overflow_error("ACE-Step inference failed") is False
    assert _looks_like_nan_or_overflow_error("tensor contains nan values") is True
    assert _looks_like_nan_or_overflow_error("fp16 overflow / inf detected") is True
    assert _looks_like_nan_or_overflow_error("non-finite loss") is True

    # ENGINE-GPU-15: CPU guard & cold runner env policy
    assert resolve_acestep_precision("cpu", "fp16", is_cuda_available=True, sm_major=8) == ("float32", "fp32")
    assert resolve_acestep_precision("cpu", "bf16", is_cuda_available=True, sm_major=8) == ("float32", "fp32")
    assert resolve_acestep_precision("cuda", "fp16", is_cuda_available=False, sm_major=None) == ("float32", "fp32")

    fake_torch = SimpleNamespace(
        float32="f32",
        float16="f16",
        bfloat16="bf16",
        cuda=SimpleNamespace(is_available=lambda: True, get_device_capability=lambda _idx=0: (8, 9)),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.delenv("ACESTEP_DTYPE", raising=False)
    monkeypatch.setenv("BDF_STUDIO_ACESTEP_PRECISION", "bf16")
    assert runner_mod.resolve_runner_cuda_dtype("cuda") == "bfloat16"
    monkeypatch.delenv("ACESTEP_DTYPE", raising=False)
    assert runner_mod.resolve_runner_cuda_dtype("cpu") == "float32"

    # ENGINE-GPU-05: Cold runner validates finite and non-silent WAVs
    nan_wav = tmp_path / "nan.wav"
    sf.write(str(nan_wav), np.full((100, 2), np.nan, dtype=np.float32), 48000, format="WAV", subtype="FLOAT")
    silent_wav = tmp_path / "silent.wav"
    sf.write(str(silent_wav), np.zeros((100, 2), dtype=np.float32), 48000)
    good_wav = _write_tone_wav(tmp_path / "good.wav", seconds=0.1)

    with pytest.raises(RuntimeError, match="non-finite"):
        runner_mod.validate_generated_audio(nan_wav)
    with pytest.raises(RuntimeError, match="silent"):
        runner_mod.validate_generated_audio(silent_wav)
    runner_mod.validate_generated_audio(good_wav)

    # ENGINE-GPU-04 & ENGINE-GPU-05 in _run_real_generate
    class _FakeHandler:
        def __init__(self):
            self.dtype = "bf16"
        def get_available_acestep_v15_models(self):
            return ["acestep-v15-turbo"]
        def is_flash_attention_available(self, _d):
            return False
        def initialize_service(self, **_kw):
            return ("ok", True)

    fake_acestep_pkg = ModuleType("acestep")
    fake_const = ModuleType("acestep.constants")
    fake_const.TASK_INSTRUCTIONS = {"text2music": "gen"}
    fake_handler_mod = ModuleType("acestep.handler")
    fake_handler_mod.AceStepHandler = _FakeHandler

    call_dtypes: list[str] = []

    def _fake_generate(handler, _lm, _params, _gcfg, save_dir=""):
        out_p = Path(save_dir) / f"out_{len(call_dtypes)}.wav"
        Path(save_dir).mkdir(parents=True, exist_ok=True)
        dt = str(getattr(handler, "dtype", "bf16"))
        call_dtypes.append(dt)
        if dt != "f32" and dt != "float32":
            # First mixed-precision run emits NaN
            sf.write(str(out_p), np.full((100, 2), np.nan, dtype=np.float32), 48000, format="WAV", subtype="FLOAT")
        else:
            _write_tone_wav(out_p, seconds=0.1)
        return SimpleNamespace(success=True, audios=[{"path": str(out_p)}])

    @dataclasses.dataclass
    class _GenParams:
        task_type: str = "text2music"
        instruction: str = ""

    @dataclasses.dataclass
    class _GenConfig:
        batch_size: int = 1

    fake_inf_mod = ModuleType("acestep.inference")
    fake_inf_mod.GenerationConfig = _GenConfig
    fake_inf_mod.GenerationParams = _GenParams
    fake_inf_mod.generate_music = _fake_generate

    monkeypatch.setitem(sys.modules, "acestep", fake_acestep_pkg)
    monkeypatch.setitem(sys.modules, "acestep.constants", fake_const)
    monkeypatch.setitem(sys.modules, "acestep.handler", fake_handler_mod)
    monkeypatch.setitem(sys.modules, "acestep.inference", fake_inf_mod)
    monkeypatch.setattr(ace_worker_mod, "enforce_handler_dtype", lambda h, dt, cast_modules=True: setattr(h, "dtype", dt) or True)

    worker_cache: dict = {}
    req_payload = {"op": "generate", "config": {"task_type": "text2music", "device": "cuda", "precision": "bf16", "save_dir": str(tmp_path / "w1")}}
    r1 = ace_worker_mod._run_real_generate(req_payload, worker_cache)
    assert r1["precision"] == "fp32" and r1["precision_fallback"] == "float32"
    # Second request stays sticky FP32 with warm_hit=True (no mixed precision reload!)
    r2 = ace_worker_mod._run_real_generate(req_payload, worker_cache)
    assert r2["warm_hit"] is True and r2["precision"] == "fp32" and r2["precision_fallback"] == ""
    assert call_dtypes == ["bfloat16", "float32", "float32"]

    # Silent output even in FP32 is rejected cleanly
    monkeypatch.setattr(fake_inf_mod, "generate_music", lambda h, _lm, _p, _g, save_dir="": (
        Path(save_dir).mkdir(parents=True, exist_ok=True),
        sf.write(str(Path(save_dir) / "zero.wav"), np.zeros((100, 2), dtype=np.float32), 48000),
        SimpleNamespace(success=True, audios=[{"path": str(Path(save_dir) / "zero.wav")}]),
    )[-1])
    with pytest.raises(RuntimeError, match="silent"):
        ace_worker_mod._run_real_generate(req_payload, worker_cache)

    # ENGINE-GPU-05 on ACEStepEngine warm path rejects silent WAV
    repo = tmp_path / "ACE-Step-1.5"
    (repo / "acestep").mkdir(parents=True)
    (repo / "cli.py").write_text("# stub\n", encoding="utf-8")
    (repo / "acestep" / "inference.py").write_text("# stub\n", encoding="utf-8")
    vram_stub = VRAMManager()
    vram_stub.available_gb = lambda: 12.0
    eng = ACEStepEngine(repo_path=repo, device="cpu", warm_worker=True, vram=vram_stub)
    eng._worker.request = lambda *_a, **_kw: {"ok": True, "output_path": str(silent_wav), "stage_timings_ms": {}}
    eng._worker.finish_activity = lambda: None
    with pytest.raises(EngineUnavailable, match="silent"):
        eng.text_to_music(tmp_path / "out_silent.wav", "pop", 2.0, 120.0)

    # ENGINE-GPU-06: Failed worker request clears cached model_config / VRAM resident estimate
    mgr = AceStepWorkerManager(repo, device="cpu")
    mgr._proc = SimpleNamespace(poll=lambda: None, pid=999)
    mgr._model_config = "acestep-v15-turbo"
    mgr._last_offload_mode = "none"
    mgr._last_precision = "bf16"
    eng._worker = mgr
    assert eng._warm_resident_gb("text2music") > 0.0
    # Simulate non-protocol failure reply in AceStepWorkerManager.request
    mgr._ensure_process = lambda: SimpleNamespace(
        poll=lambda: None,
        pid=999,
        stdin=io.StringIO(),
        stdout=io.StringIO(json.dumps({"ok": False, "error": "oom"}) + "\n"),
    )
    with pytest.raises(EngineUnavailable, match="oom"):
        mgr.request({"op": "generate", "config": {}})
    assert mgr.status()["model_config"] is None
    assert mgr.status()["offload_mode"] is None
    assert eng._warm_resident_gb("text2music") == 0.0


# ---------------------------------------------------------------------------
# VRAM & Demucs Separation: ENGINE-GPU-07, 08, 17, 20
# ---------------------------------------------------------------------------


def test_vram_try_finally_cancel_status_snapshot_and_demucs_timeout(tmp_path: Path, monkeypatch):
    # ENGINE-GPU-07: Failure during lock_path setup must NOT leak _active slot
    vram = VRAMManager(budget_gb=12.0)
    vram.available_gb = lambda: 12.0
    monkeypatch.setenv("BDF_STUDIO_VRAM_LOCK_PATH", str(tmp_path / "nonexistent_parent" / "vram.lock"))
    orig_mkdir = Path.mkdir

    def _fail_mkdir(self, *args, **kwargs):
        if self.name == "nonexistent_parent":
            raise PermissionError("read-only lock dir")
        return orig_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _fail_mkdir)
    with pytest.raises(PermissionError):
        with vram.acquire("ace-step-1.5", 4.0):
            pass
    assert vram.status()["active"] is None
    monkeypatch.undo()

    # ENGINE-GPU-08: cancel_check aborts waiting acquire cleanly
    monkeypatch.setenv("BDF_STUDIO_VRAM_LOCK_PATH", str(tmp_path / "vram_cancel.lock"))
    vram2 = VRAMManager(budget_gb=12.0)
    vram2.available_gb = lambda: 12.0
    entered = threading.Event()
    release_holder = threading.Event()

    def _holder():
        with vram2.acquire("soulx-singer", 4.0):
            entered.set()
            release_holder.wait(timeout=60.0)

    t_hold = threading.Thread(target=_holder)
    t_hold.start()
    assert entered.wait(timeout=15.0)

    token = CancellationToken()
    monkeypatch.setattr("bdf_studio.engines.separation.importlib.util.find_spec", lambda name: object())
    src_audio = _write_tone_wav(tmp_path / "mix.wav", seconds=0.2)
    threading.Timer(0.15, token.cancel).start()
    sep = DemucsStemSeparator(vram=vram2)
    with pytest.raises(JobCancelled):
        sep.separate(src_audio, tmp_path / "sep_out", cancellation=token)
    release_holder.set()
    t_hold.join(timeout=15.0)

    # ENGINE-GPU-17: Demucs default timeout & TimeoutExpired surfaced cleanly
    sep_timeout = DemucsStemSeparator(vram=vram2, timeout_s=0.15)
    monkeypatch.setattr(
        "bdf_studio.engines.separation.run_cancellable",
        lambda cmd, cancel, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, kw["timeout"])),
    )
    with pytest.raises(RuntimeError, match="timed out"):
        sep_timeout.separate(src_audio, tmp_path / "sep_timeout")
    assert vram2.status()["active"] is None

    # ENGINE-GPU-20: VRAMManager.status() never raises AttributeError under concurrent acquire/release
    errors: list[BaseException] = []
    stop_flag = threading.Event()

    def _churn():
        for _ in range(15):
            with vram2.acquire("test", 1.0):
                time.sleep(0.005)
        stop_flag.set()

    def _poller():
        while not stop_flag.is_set():
            try:
                _ = vram2.status()
            except BaseException as exc:
                errors.append(exc)

    tc = threading.Thread(target=_churn)
    tp = threading.Thread(target=_poller)
    tc.start()
    tp.start()
    tc.join(timeout=5.0)
    stop_flag.set()
    tp.join(timeout=5.0)
    assert not errors


# ---------------------------------------------------------------------------
# SoulX: ENGINE-GPU-15 (CLI/CPU precision), 18 (F0 cache), 19 (read-only cache)
# ---------------------------------------------------------------------------


def test_soulx_precision_corrupt_f0_cache_and_readonly_norm_ref(tmp_path: Path, monkeypatch):
    # ENGINE-GPU-18: Empty/corrupt .npy F0 cache returns False instead of EOFError
    empty_npy = tmp_path / "empty.npy"
    empty_npy.write_bytes(b"")
    assert _valid_f0_cache(empty_npy) is False

    # ENGINE-GPU-19: Read-only/failing normalized-ref cache falls back to original source
    quiet_src = _write_tone_wav(tmp_path / "quiet.wav", seconds=0.5, sr=24000, amp=0.05)
    with monkeypatch.context() as mp:
        mp.setattr(soulx_mod, "atomic_replace", lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError("read-only")))
        assert prepare_normalized_reference(quiet_src, cache_root=tmp_path / "norm_cache") == quiet_src

    # ENGINE-GPU-15: SoulX CPU guard prevents --fp16 even when BDF_STUDIO_SOULX_PRECISION=fp16
    repo = tmp_path / "SoulX-Singer"
    (repo / "cli").mkdir(parents=True)
    (repo / "cli" / "inference.py").write_text("", encoding="utf-8")
    (repo / "soulxsinger" / "utils" / "phoneme").mkdir(parents=True)
    (repo / "soulxsinger" / "utils" / "phoneme" / "phone_set.json").write_text(json.dumps(["zh_ni3", "<SP>"]), encoding="utf-8")
    ckpt = repo / "pretrained_models" / "SoulX-Singer" / "model.pt"
    ckpt.parent.mkdir(parents=True)
    ckpt.write_bytes(b"pt")

    monkeypatch.setenv("BDF_STUDIO_SOULX_PRECISION", "fp16")
    sx_vram = VRAMManager()
    sx_vram.available_gb = lambda: 12.0
    eng = SoulXSingerEngine(repo_path=repo, device="cpu", warm_worker=False, vram=sx_vram)
    monkeypatch.setattr(eng, "preprocess_reference", lambda *_a, **_kw: tmp_path / "meta.json")
    cmds: list[list[str]] = []

    def _fake_checked(cmd, *_a, **_kw):
        cmds.append(list(cmd))
        sd = Path(cmd[cmd.index("--save_dir") + 1])
        sd.mkdir(parents=True, exist_ok=True)
        _write_tone_wav(sd / "generated.wav", seconds=0.4, sr=24000)

    monkeypatch.setattr(soulx_mod, "_run_checked", _fake_checked)
    proj = Project(bpm=120)
    tr = Track(name="Lead", language="zh")
    tr.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    proj.add_track(tr)
    eng.render_score(proj, tr, tmp_path / "sx_cpu.wav", reference_voice=quiet_src)
    assert cmds and "--fp16" not in cmds[0]


# ---------------------------------------------------------------------------
# MIDI-DDSP, FluidSynth, Speech, Processes, Plugins, Downloader
# ---------------------------------------------------------------------------


def test_midi_ddsp_isolated_import_and_preserved_controller_curves(tmp_path: Path):
    # ENGINE-LOCAL-01: midi_ddsp_render.py imports cleanly in isolated Python without bdf_studio
    render_script = Path(acestep_mod.__file__).resolve().with_name("midi_ddsp_render.py")
    isolated_code = (
        "import importlib.util, sys; "
        "sys.modules['bdf_studio'] = None; "
        f"spec = importlib.util.spec_from_file_location('midi_ddsp_render_iso', {str(render_script)!r}); "
        "mod = importlib.util.module_from_spec(spec); "
        "spec.loader.exec_module(mod); "
        "print(mod.FRAME_RATE)"
    )
    res = subprocess.run(
        [sys.executable, "-c", isolated_code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert res.stdout.strip() == "250"

    # ENGINE-LOCAL-02: pitch_bend and cc11 controller_curves preserved into MIDI & guard stock CLI
    proj = Project(bpm=120, ppq=480)
    tr = Track(name="AI Violin", type=TrackType.AI_INSTRUMENT, instrument_name="violin", midi_program=40)
    from bdf_studio.core.midi_clips import create_midi_clip, replace_midi_clip_notes
    proj.add_track(tr)
    clip = create_midi_clip(proj, tr.id, 0, 960)
    replace_midi_clip_notes(proj, clip.id, [{"start_ticks": 0, "duration_ticks": 960, "pitch": 69, "velocity": 100}])
    clip.controller_curves["pitch_bend"] = [MidiControlPoint(tick=0, value=0), MidiControlPoint(tick=480, value=2048)]
    clip.controller_curves["cc11"] = [MidiControlPoint(tick=0, value=64), MidiControlPoint(tick=480, value=120)]

    # Stock launcher without sibling python refuses to silently drop pitch_bend/CC
    stock_launcher = tmp_path / "midi_ddsp_synthesize.py"
    stock_launcher.write_text("# stock stub\n", encoding="utf-8")
    with pytest.raises(EngineUnavailable, match="pitchbend/CC"):
        MidiDDSPEngine(str(stock_launcher)).render_track(proj, tr, tmp_path / "stock_fail.wav")

    # Sibling python + driver receives exported MIDI containing pitchwheel and control_change
    captured_mid = tmp_path / "captured.mid"
    sibling_py = tmp_path / "python.py"
    sibling_py.write_text(
        f"""import shutil, sys
from pathlib import Path
import numpy as np, soundfile as sf
args = sys.argv
shutil.copyfile(args[args.index('--midi_path') + 1], {str(captured_mid)!r})
out = Path(args[args.index('--output_dir') + 1]) / 'instrument'
out.mkdir(parents=True, exist_ok=True)
t = np.arange(8000, dtype=np.float32) / 16000.0
sf.write(str(out / 'mix.wav'), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), 16000)
""",
        encoding="utf-8",
    )
    out_wav = MidiDDSPEngine(str(stock_launcher)).render_track(proj, tr, tmp_path / "driver_ok.wav")
    assert out_wav.is_file()
    mid = mido.MidiFile(str(captured_mid))
    msg_types = {m.type for trk in mid.tracks for m in trk}
    assert "pitchwheel" in msg_types
    assert "control_change" in msg_types


def test_speech_nostdin_cancellable_and_piper_import_error(tmp_path: Path, monkeypatch):
    engine = PiperSpeechEngine(tmp_path / "voices")

    # CHILD-SPEECH-07: Missing piper_tts raises clean RuntimeError, not ModuleNotFoundError
    monkeypatch.setitem(sys.modules, "piper_tts", None)
    with pytest.raises(RuntimeError, match="Piper speech runtime is missing"):
        engine.synthesize(tmp_path / "s.wav", "Hello", "en_US-lessac-medium")
    with pytest.raises(RuntimeError, match="Piper speech runtime is missing"):
        engine.synthesize_row_segment(SimpleNamespace(voice="en_US-lessac-medium", text="Hello", speed=1.0))

    # ENGINE-LOCAL-04 + ENGINE-LOCAL-07: ffmpeg gets -nostdin, stdin=DEVNULL, and run_cancellable
    class _FakePiperVoice:
        @staticmethod
        def load(*_a, **_kw):
            return _FakePiperVoice()

        def synthesize(self, _text, _cfg):
            t = np.arange(4410, dtype=np.float32) / 44100.0
            yield SimpleNamespace(audio_float_array=(0.2 * np.sin(2 * np.pi * 300 * t)).astype(np.float32), sample_rate=44100)

    fake_piper = ModuleType("piper_tts")
    fake_piper.PiperVoice = _FakePiperVoice
    fake_piper.SynthesisConfig = lambda length_scale=1.0, sentence_silence=0.16: SimpleNamespace()
    monkeypatch.setitem(sys.modules, "piper_tts", fake_piper)
    (tmp_path / "voices" / "en_US-lessac-medium.onnx").write_bytes(b"ONNX")
    (tmp_path / "voices" / "en_US-lessac-medium.onnx.json").write_text("{}", encoding="utf-8")

    captured_calls: list[tuple[list[str], dict]] = []

    def _fake_run_cancellable(cmd, token, **kwargs):
        captured_calls.append((list(cmd), dict(kwargs)))
        if token is not None and token.cancelled:
            raise JobCancelled("cancelled")
        out_wav = Path(cmd[-1])
        _write_tone_wav(out_wav, seconds=0.2, sr=44100)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("bdf_studio.engines.speech.run_cancellable", _fake_run_cancellable)
    engine.synthesize(tmp_path / "speech_ok.wav", "Hello", "en_US-lessac-medium")
    assert len(captured_calls) == 1
    assert "-nostdin" in captured_calls[0][0]
    assert captured_calls[0][1]["stdin"] is subprocess.DEVNULL

    rows = [SimpleNamespace(voice="en_US-lessac-medium", text="Row 1", speed=1.0, pitch=0.0, pause_after_ms=0.0)]
    engine.synthesize_storyboard(tmp_path / "sb_ok.wav", rows)
    assert len(captured_calls) == 2
    assert "-nostdin" in captured_calls[1][0]
    assert captured_calls[1][1]["stdin"] is subprocess.DEVNULL


def test_processes_killpg_descendants_and_pipe_close_on_cancel(tmp_path: Path):
    # ENGINE-LOCAL-05: Grandchild ignoring SIGTERM and holding stdout/stderr open is terminated & unblocks
    pid_file = tmp_path / "grandchild.pid"
    parent_script = (
        "import pathlib, signal, subprocess, sys, time; "
        f"pfile = pathlib.Path({str(pid_file)!r}); "
        "child = subprocess.Popen([sys.executable, '-S', '-c', "
        "\"import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)\"]); "
        "pfile.write_text(str(child.pid), encoding='utf-8'); "
        "time.sleep(30)"
    )
    token = CancellationToken()
    out_box: dict[str, BaseException] = {}

    def _run():
        try:
            run_cancellable([sys.executable, "-S", "-c", parent_script], token, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        except BaseException as exc:
            out_box["exc"] = exc

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    deadline = time.monotonic() + 30.0
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pid_file.exists()
    grandchild_pid = int(pid_file.read_text(encoding="utf-8"))

    t0 = time.monotonic()
    token.cancel()
    th.join(timeout=15.0)
    elapsed = time.monotonic() - t0
    assert not th.is_alive()
    assert elapsed < 10.0
    assert isinstance(out_box.get("exc"), JobCancelled)

    # Confirm grandchild was actually killed (allow brief async zombie reap by init/subreaper)
    reap_deadline = time.monotonic() + 2.0
    alive = True
    while time.monotonic() < reap_deadline:
        try:
            os.kill(grandchild_pid, 0)
        except OSError:
            alive = False
            break
        stat_path = Path(f"/proc/{grandchild_pid}/stat")
        if stat_path.exists():
            try:
                stat_txt = stat_path.read_text(encoding="utf-8")
                if stat_txt.rpartition(")")[2].lstrip().startswith("Z"):
                    alive = False
                    break
            except OSError:
                alive = False
                break
        time.sleep(0.02)
    assert alive is False


def test_fluidsynth_sf2_header_plugin_timeout_import_and_hf_endpoint(tmp_path: Path, monkeypatch):
    # ENGINE-LOCAL-06: Reject >1MiB non-SF2 junk and accept small valid RIFF/sfbk SF2
    junk_sf2 = tmp_path / "junk.sf2"
    junk_sf2.write_bytes(b"\x00" * (1024 * 1024 + 128))
    monkeypatch.setenv("BDF_STUDIO_FLUIDSYNTH_SF2", str(junk_sf2))
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "empty_data"))
    assert fluidsynth_mod.find_gm_soundfont() is None

    small_sf2 = tmp_path / "tiny.sf2"
    small_sf2.write_bytes(b"RIFF\x24\x00\x00\x00sfbkLIST")
    monkeypatch.setenv("BDF_STUDIO_FLUIDSYNTH_SF2", str(small_sf2))
    assert fluidsynth_mod.find_gm_soundfont() == str(small_sf2)

    # ENGINE-LOCAL-08: Detached descendant holding pipes cannot bypass inspection timeout
    detached_cmd = [
        sys.executable,
        "-S",
        "-c",
        (
            "import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-S', '-c', 'import time; time.sleep(20)'], start_new_session=True); "
            "time.sleep(20)"
        ),
    ]
    t0 = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        plugins_mod._run_inspection_worker(detached_cmd, timeout=0.5)
    assert time.monotonic() - t0 < 10.0

    # ENGINE-LOCAL-09: Broken pedalboard ImportError wraps into PluginHostUnavailableError
    monkeypatch.delenv(plugins_mod.FIXTURE_ENV, raising=False)
    monkeypatch.delenv("BDF_STUDIO_CI_PLUGIN_FIXTURE", raising=False)
    monkeypatch.setattr(plugins_mod, "_import_host_module", lambda: (_ for _ in ()).throw(ImportError("broken native so")))
    dummy_effect = EffectInstance(
        type="external_plugin",
        external_plugin=ExternalPluginSettings(
            id="p1",
            name="TestPlug",
            format="vst3",
            path=str(tmp_path / "plug.vst3"),
            kind="effect",
        ),
    )
    with pytest.raises(plugins_mod.PluginHostUnavailableError, match="not importable"):
        plugins_mod.process_external_plugin_effect(dummy_effect, np.zeros((100, 2), dtype=np.float32), 48000)

    # ENGINE-LOCAL-11: download_hf passes endpoint= directly without mutating global HF_ENDPOINT
    captured_hf: list[dict] = []

    def _fake_snapshot_download(*, repo_id, local_dir, endpoint=None, **_kw):
        captured_hf.append({"repo_id": repo_id, "local_dir": local_dir, "endpoint": endpoint})
        return local_dir

    fake_hf = ModuleType("huggingface_hub")
    fake_hf.snapshot_download = _fake_snapshot_download
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)
    monkeypatch.delenv("HF_ENDPOINT", raising=False)

    downloader_mod.download_hf("org/repo", tmp_path / "hf_dst", endpoint="https://hf-mirror.example")
    assert captured_hf == [
        {"repo_id": "org/repo", "local_dir": str(tmp_path / "hf_dst"), "endpoint": "https://hf-mirror.example"}
    ]
    assert "HF_ENDPOINT" not in os.environ
