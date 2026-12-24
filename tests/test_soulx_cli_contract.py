import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from bdf_studio.core.models import EnvelopePoint, Note, Project, Track, Vibrato
from bdf_studio.engines.soulx import (
    SoulXSingerEngine,
    build_soulx_target_metadata,
    continuation_seed_pair,
    resolve_soulx_control_mode,
)
from bdf_studio.engines.vram import VRAMManager


@pytest.fixture(autouse=True)
def _stub_available_vram_for_mocked_cli_tests(monkeypatch):
    monkeypatch.setattr(VRAMManager, "available_gb", lambda self: 12.0)


def _write_generated_wav(path: Path) -> None:
    import soundfile as sf

    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.linspace(0.0, 1.0, 7200, dtype=np.float32), 24000)


def _fake_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "soulx"
    (repo / "cli").mkdir(parents=True)
    (repo / "cli/inference.py").write_text("", encoding="utf-8")
    (repo / "soulxsinger/utils/phoneme").mkdir(parents=True)
    (repo / "soulxsinger/utils/phoneme/phone_set.json").write_text(
        json.dumps(["<PAD>", "<SP>", "<BOW>", "<EOW>", "<SEP>", "zh_ni3", "zh_hao3"]),
        encoding="utf-8",
    )
    model = repo / "pretrained_models/SoulX-Singer/model.pt"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"checkpoint")
    return repo


def test_plain_score_render_defaults_to_score_control_without_auto_transpose(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    engine = SoulXSingerEngine(repo_path=repo)
    project = Project(bpm=120)
    track = Track(name="Lead", language="zh")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    project.add_track(track)
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"wav")
    commands = []

    monkeypatch.setattr(SoulXSingerEngine, "preprocess_reference", lambda self, *args, **kwargs: tmp_path / "prompt.json")

    def fake_run(cmd, cancellation, **kwargs):
        commands.append(cmd)
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        _write_generated_wav(save_dir / "generated.wav")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", fake_run)
    output = engine.render_score(project, track, tmp_path / "out.wav", reference_voice=reference)

    import soundfile as sf
    rendered, sample_rate = sf.read(str(output))
    assert sample_rate == 24000
    assert len(rendered) == 4800
    assert rendered[0] == pytest.approx(0.0, abs=1e-6)
    assert rendered[120] == pytest.approx((2400 + 120) / 7199, abs=0.002)

    assert len(commands) == 1
    cmd = commands[0]
    assert cmd[cmd.index("--control") + 1] == "score"
    assert "--auto_shift" not in cmd
    assert "--fp16" not in cmd
    assert cmd[cmd.index("--pitch_shift") + 1] == "0"


def test_pitch_edits_and_explicit_modes_select_soulx_control_mode(tmp_path, monkeypatch):
    plain = Track(name="Plain", language="zh", notes=[Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你")])
    assert resolve_soulx_control_mode(plain) == "score"

    flat_zero = plain.model_copy(deep=True)
    flat_zero.automation.pitch_cents = [EnvelopePoint(ticks=0, value=0.0), EnvelopePoint(ticks=480, value=0.0)]
    assert resolve_soulx_control_mode(flat_zero) == "score"

    with_cents = plain.model_copy(deep=True)
    with_cents.automation.pitch_cents = [EnvelopePoint(ticks=0, value=25.0)]
    assert resolve_soulx_control_mode(with_cents) == "melody"

    with_voiceless = plain.model_copy(deep=True)
    with_voiceless.automation.pitch_cents = [EnvelopePoint(ticks=0, value=0.0, voiced=False)]
    assert resolve_soulx_control_mode(with_voiceless) == "melody"

    with_abs_pitch = plain.model_copy(deep=True)
    with_abs_pitch.automation.pitch_cents = [EnvelopePoint(ticks=0, value=0.0, absolute_pitch=62.0)]
    assert resolve_soulx_control_mode(with_abs_pitch) == "melody"

    with_vibrato = plain.model_copy(deep=True)
    with_vibrato.notes[0].vibrato = Vibrato(start_ratio=0.3, depth_cents=25.0, frequency_hz=5.0)
    assert resolve_soulx_control_mode(with_vibrato) == "melody"

    with_mod = plain.model_copy(deep=True)
    with_mod.notes[0].pitch_modulation = 0.5
    assert resolve_soulx_control_mode(with_mod) == "score"

    forced_score = with_cents.model_copy(deep=True)
    forced_score.vocal_control_mode = "score"
    assert resolve_soulx_control_mode(forced_score) == "score"

    forced_melody = plain.model_copy(deep=True)
    forced_melody.vocal_control_mode = "melody"
    assert resolve_soulx_control_mode(forced_melody) == "melody"

    repo = _fake_repo(tmp_path)
    engine = SoulXSingerEngine(repo_path=repo)
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"wav")
    commands = []
    monkeypatch.setattr(SoulXSingerEngine, "preprocess_reference", lambda self, *args, **kwargs: tmp_path / "prompt.json")

    def fake_run(cmd, cancellation, **kwargs):
        commands.append(cmd)
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        _write_generated_wav(save_dir / "generated.wav")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", fake_run)
    project = Project(bpm=120, tracks=[with_cents])
    engine.render_score(project, with_cents, tmp_path / "melody.wav", reference_voice=reference)
    assert commands[-1][commands[-1].index("--control") + 1] == "melody"


def test_svc_preserves_source_absolute_pitch_without_auto_transpose(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    (repo / "pretrained_models/SoulX-Singer/model-svc.pt").write_bytes(b"checkpoint")
    engine = SoulXSingerEngine(repo_path=repo)
    source = tmp_path / "source.wav"
    reference = tmp_path / "reference.wav"
    source.write_bytes(b"source")
    reference.write_bytes(b"reference")
    commands = []

    monkeypatch.setattr(SoulXSingerEngine, "_extract_f0_with_preprocess", lambda self, audio, work_dir, *args, **kwargs: tmp_path / f"{audio.stem}_f0.npy")

    def fake_run(cmd, cancellation, **kwargs):
        commands.append(cmd)
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        _write_generated_wav(save_dir / "generated.wav")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", fake_run)
    engine.convert_voice(source, reference, tmp_path / "converted.wav")

    assert len(commands) == 1
    cmd = commands[0]
    assert cmd[cmd.index("-m") + 1] == "cli.inference_svc"
    assert "--auto_shift" not in cmd
    assert "--fp16" not in cmd
    assert cmd[cmd.index("--pitch_shift") + 1] == "0"


def test_reference_preprocess_cache_reuses_content_language_and_revision_key(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("BDF_STUDIO_SOULX_CACHE", str(cache_root))
    engine = SoulXSingerEngine(repo_path=repo)
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"voice-bytes")
    commands = []

    def fake_run(cmd, cancellation, **kwargs):
        commands.append(list(cmd))
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        (save_dir / "metadata.json").write_text('[{"duration": "1", "phoneme": "zh_ni3"}]', encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", fake_run)
    first = engine.preprocess_reference(reference, tmp_path / "first", "Mandarin")
    second = engine.preprocess_reference(reference, tmp_path / "second", "Mandarin")

    assert len(commands) == 1
    audio_arg = Path(commands[0][commands[0].index("--audio_path") + 1])
    assert audio_arg != reference
    assert audio_arg.parent == tmp_path / "first"
    assert audio_arg.read_bytes() == b"voice-bytes"
    assert not reference.with_suffix(".json").exists()
    assert first == second
    assert first.exists()
    assert cache_root in first.parents
    assert first.read_text(encoding="utf-8").startswith('[{"duration"')

    english = engine.preprocess_reference(reference, tmp_path / "english", "English")
    assert len(commands) == 2
    assert english != first

    reference.write_bytes(b"changed-voice-bytes")
    changed = engine.preprocess_reference(reference, tmp_path / "changed", "Mandarin")
    assert len(commands) == 3
    assert changed != first


def test_svc_f0_preprocess_cache_reuses_identical_audio(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("BDF_STUDIO_SOULX_CACHE", str(cache_root))
    engine = SoulXSingerEngine(repo_path=repo)
    audio = tmp_path / "vocal.wav"
    audio.write_bytes(b"same-audio")
    commands = []

    def fake_run(cmd, cancellation, **kwargs):
        commands.append(list(cmd))
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        np.save(save_dir / "vocal_f0.npy", np.array([0.0, 220.0], dtype=np.float32))
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", fake_run)
    first = engine._extract_f0_with_preprocess(audio, tmp_path / "first")
    second = engine._extract_f0_with_preprocess(audio, tmp_path / "second")

    assert len(commands) == 1
    assert first == second
    assert first.exists()
    assert cache_root in first.parents
    assert np.load(first).tolist() == [0.0, 220.0]

    audio.write_bytes(b"different-audio")
    changed = engine._extract_f0_with_preprocess(audio, tmp_path / "changed")
    assert len(commands) == 2
    assert changed != first


def test_repeated_score_render_reuses_reference_preprocess_cache(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    monkeypatch.setenv("BDF_STUDIO_SOULX_CACHE", str(tmp_path / "cache"))
    engine = SoulXSingerEngine(repo_path=repo)
    project = Project(bpm=120)
    track = Track(name="Lead", language="zh")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    project.add_track(track)
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"voice-bytes")
    commands = []

    def fake_run(cmd, cancellation, **kwargs):
        commands.append(list(cmd))
        if "preprocess.pipeline" in cmd:
            save_dir = Path(cmd[cmd.index("--save_dir") + 1])
            save_dir.mkdir(parents=True, exist_ok=True)
            (save_dir / "metadata.json").write_text('[{"duration": "1", "phoneme": "zh_ni3"}]', encoding="utf-8")
        else:
            save_dir = Path(cmd[cmd.index("--save_dir") + 1])
            save_dir.mkdir(parents=True, exist_ok=True)
            _write_generated_wav(save_dir / "generated.wav")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", fake_run)
    engine.render_score(project, track, tmp_path / "first.wav", reference_voice=reference)
    engine.render_score(project, track, tmp_path / "second.wav", reference_voice=reference)

    preprocess_count = sum(1 for cmd in commands if "preprocess.pipeline" in cmd)
    inference_count = sum(1 for cmd in commands if "cli.inference" in cmd)
    assert preprocess_count == 1
    assert inference_count == 2


def test_invalid_reference_cache_is_recomputed_and_cache_write_failure_is_nonfatal(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    monkeypatch.setenv("BDF_STUDIO_SOULX_CACHE", str(tmp_path / "cache"))
    engine = SoulXSingerEngine(repo_path=repo)
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"voice-bytes")
    commands = []

    def fake_run(cmd, cancellation, **kwargs):
        commands.append(list(cmd))
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        (save_dir / "metadata.json").write_text('[{"duration": "1", "phoneme": "zh_ni3"}]', encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", fake_run)
    cached = engine.preprocess_reference(reference, tmp_path / "first", "Mandarin")
    cached.write_text("corrupt", encoding="utf-8")
    recomputed = engine.preprocess_reference(reference, tmp_path / "second", "Mandarin")
    assert len(commands) == 2
    assert recomputed == cached
    assert recomputed.read_text(encoding="utf-8").startswith('[{"duration"')

    def broken_copy(source, destination):
        raise OSError("cache read-only")

    monkeypatch.setattr("bdf_studio.engines.soulx._atomic_copy", broken_copy)
    reference.write_bytes(b"uncacheable-voice")
    fallback_workdir = tmp_path / "fallback"
    fallback = engine.preprocess_reference(reference, fallback_workdir, "Mandarin")
    assert len(commands) == 3
    assert fallback == fallback_workdir / "metadata.json"
    assert fallback.exists()


def test_score_preprocess_and_inference_share_one_vram_reservation(tmp_path, monkeypatch):
    from contextlib import contextmanager

    repo = _fake_repo(tmp_path)
    engine = SoulXSingerEngine(repo_path=repo)
    events = []

    class RecordingVRAM:
        @contextmanager
        def acquire(self, engine_name, estimated_gb):
            events.append("vram-enter")
            yield
            events.append("vram-exit")

    engine.vram = RecordingVRAM()
    project = Project(bpm=120)
    track = Track(name="Lead", language="zh")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    project.add_track(track)
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"wav")

    def preprocess(*args, **kwargs):
        events.append("preprocess")
        return tmp_path / "prompt.json"

    def infer(cmd, cancellation, **kwargs):
        events.append("inference")
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        _write_generated_wav(save_dir / "generated.wav")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(SoulXSingerEngine, "preprocess_reference", preprocess)
    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", infer)
    engine.render_score(project, track, tmp_path / "out.wav", reference_voice=reference)

    assert events == ["vram-enter", "preprocess", "inference", "vram-exit"]


def test_svc_f0_extraction_and_inference_share_one_vram_reservation(tmp_path, monkeypatch):
    from contextlib import contextmanager

    repo = _fake_repo(tmp_path)
    (repo / "pretrained_models/SoulX-Singer/model-svc.pt").write_bytes(b"checkpoint")
    engine = SoulXSingerEngine(repo_path=repo)
    events = []

    class RecordingVRAM:
        @contextmanager
        def acquire(self, engine_name, estimated_gb):
            events.append("vram-enter")
            yield
            events.append("vram-exit")

    engine.vram = RecordingVRAM()
    source = tmp_path / "source.wav"
    reference = tmp_path / "reference.wav"
    source.write_bytes(b"source")
    reference.write_bytes(b"reference")

    def extract(self, audio, work_dir, *args, **kwargs):
        events.append(f"f0:{audio.stem}")
        return tmp_path / f"{audio.stem}.npy"

    def infer(cmd, cancellation, **kwargs):
        events.append("inference")
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        _write_generated_wav(save_dir / "generated.wav")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(SoulXSingerEngine, "_extract_f0_with_preprocess", extract)
    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", infer)
    engine.convert_voice(source, reference, tmp_path / "converted.wav")

    assert events == ["vram-enter", "f0:reference", "f0:source", "inference", "vram-exit"]


def test_svc_manual_and_auto_transpose_map_to_upstream_contract(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    (repo / "pretrained_models/SoulX-Singer/model-svc.pt").write_bytes(b"checkpoint")
    engine = SoulXSingerEngine(repo_path=repo)
    source = tmp_path / "source.wav"
    reference = tmp_path / "reference.wav"
    source.write_bytes(b"source")
    reference.write_bytes(b"reference")
    commands = []
    monkeypatch.setattr(SoulXSingerEngine, "_extract_f0_with_preprocess", lambda self, audio, work_dir, *args, **kwargs: tmp_path / f"{audio.stem}_f0.npy")

    def fake_run(cmd, cancellation, **kwargs):
        commands.append(list(cmd))
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        _write_generated_wav(save_dir / "generated.wav")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("bdf_studio.engines.soulx.run_cancellable", fake_run)
    engine.convert_voice(source, reference, tmp_path / "down.wav", pitch_shift=-3)
    engine.convert_voice(source, reference, tmp_path / "auto.wav", auto_shift=True)

    manual, automatic = commands
    assert manual[manual.index("--pitch_shift") + 1] == "-3"
    assert "--auto_shift" not in manual
    assert automatic[automatic.index("--pitch_shift") + 1] == "0"
    assert "--auto_shift" in automatic

def test_per_note_language_override_routes_soulx_tokens(tmp_path):
    phoneset = tmp_path / "phoneset.json"
    phoneset.write_text(json.dumps(["<SP>", "zh_ni3", "en_HH", "en_AH0", "en_L", "en_OW1"]), encoding="utf-8")
    project = Project(bpm=120)
    track = Track(name="Lead", language="zh")
    mandarin = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你")
    english = Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="hello", language="en")
    track.add_note(mandarin)
    track.add_note(english)
    project.add_track(track)
    metadata = build_soulx_target_metadata(project, track, phoneset)
    phonemes = metadata[0]["phoneme"].split()
    assert "zh_ni3" in phonemes
    assert "en_HH-AH0-L-OW1" in phonemes
    assert english.phonemes
    assert english.language == "en"

def test_initial_melisma_uses_explicit_cross_clip_continuation_seed(tmp_path):
    phoneset = tmp_path / "phoneset.json"
    phoneset.write_text(json.dumps(["<SP>", "zh_ni3"]), encoding="utf-8")
    project = Project(bpm=120)
    track = Track(name="Lead", language="zh")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="-"))
    project.add_track(track)

    metadata = build_soulx_target_metadata(project, track, phoneset, continuation_seed=("zh_ni3", "你"))[0]
    phonemes = metadata["phoneme"].split()
    texts = metadata["text"].split()
    types = metadata["note_type"].split()
    index = phonemes.index("zh_ni3")
    assert texts[index] == "你"
    assert types[index] == "3"


def test_continuation_seed_pair_uses_source_language_and_representable_override(tmp_path):
    phoneset = {"<SP>", "en_HH-AH0-L-OW1", "en_HH", "en_AH0", "en_L", "en_OW1"}
    seed = {"lyric": "hello", "language": "en", "phoneme_symbols": ["HH", "AH0", "L", "OW1"]}
    assert continuation_seed_pair(seed, "zh", phoneset) == ("en_HH-AH0-L-OW1", "hello")


def test_trim_score_preroll_can_keep_leading_consonant_audio(tmp_path):
    import numpy as np
    import soundfile as sf

    from bdf_studio.engines.soulx import _trim_score_preroll

    sr = 24000
    t = np.arange(int(0.5 * sr), dtype=np.float64) / sr
    signal = np.zeros((len(t), 1), dtype=np.float32)
    # Pre-onset consonant burst inside [0.055s, 0.095s), vowel starting at 0.100s.
    c_start, c_end = int(0.055 * sr), int(0.095 * sr)
    signal[c_start:c_end, 0] = 0.35
    v_start, v_end = int(0.100 * sr), int(0.450 * sr)
    signal[v_start:v_end, 0] = (0.5 * np.sin(2 * np.pi * 440.0 * t[:v_end - v_start])).astype(np.float32)

    generated = tmp_path / "generated.wav"
    sf.write(generated, signal, sr)

    trimmed_default = tmp_path / "default.wav"
    _trim_score_preroll(generated, trimmed_default, preroll_s=0.1, keep_preroll_s=0.0)
    out_default, _ = sf.read(trimmed_default, always_2d=True)
    assert out_default.shape[0] == int(round(0.4 * sr))

    trimmed_kept = tmp_path / "kept.wav"
    _trim_score_preroll(generated, trimmed_kept, preroll_s=0.1, keep_preroll_s=0.1)
    out_kept, _ = sf.read(trimmed_kept, always_2d=True)
    assert out_kept.shape[0] == int(round(0.5 * sr))
    assert abs(float(out_kept[0, 0])) < 1e-5
    assert float(np.sqrt(np.mean(np.square(out_kept[int(0.06 * sr):int(0.09 * sr), 0])))) > 0.25

