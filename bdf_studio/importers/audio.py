from __future__ import annotations

import argparse
import gc
import json
import os
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np

from bdf_studio.core.audio import check_decode_budget, read_audio, resample_linear
from bdf_studio.core.audio_file_imports import probe_audio_file
from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import Note, PitchPoint, Project, Track
from bdf_studio.core.pitch import correct_octave_errors, hz_to_midi
from bdf_studio.core.platform_utils import env_get, is_windows, subprocess_no_window_kwargs


def pitch_points_from_midi(
    midi_values,
    base_pitch: int,
    frame_ms: float = 10.0,
    *,
    hop_samples: int | None = None,
    sample_rate: int | None = None,
) -> list[PitchPoint]:
    """Convert measured unwrapped MIDI frames into editable cent offsets.

    NaN/unvoiced frames are ignored. A small median window suppresses isolated octave or
    pyin artifacts without quantizing genuine slides back to semitones.
    """
    step_ms = (
        (int(hop_samples) / float(sample_rate)) * 1000.0
        if hop_samples is not None and sample_rate is not None and int(sample_rate) > 0
        else float(frame_ms)
    )
    values = np.asarray(midi_values, dtype=float)
    finite = np.isfinite(values)
    if not finite.any():
        return []
    cents = np.full(len(values), np.nan)
    cents[finite] = (values[finite] - float(base_pitch)) * 100.0
    smoothed = np.full(len(values), np.nan)
    for index in np.where(finite)[0]:
        window = cents[max(0, index - 2):min(len(cents), index + 3)]
        window = window[np.isfinite(window)]
        if len(window):
            smoothed[index] = float(np.median(window))
    points: list[PitchPoint] = []
    last_index = -10**9
    last_cents = 0.0
    finite_indices = list(np.where(np.isfinite(smoothed))[0])
    for position, index in enumerate(finite_indices):
        value = float(smoothed[index])
        endpoint = position == 0 or position == len(finite_indices) - 1
        enough_time = index - last_index >= max(1, int(round(30.0 / step_ms)))
        enough_change = abs(value - last_cents) >= 3.0
        if endpoint or (enough_time and enough_change):
            points.append(PitchPoint(offset_ms=round(float(index) * step_ms, 3), cents=round(value, 2)))
            last_index = index
            last_cents = value
    return points

def audio_to_midi_notes(audio_path: Path, project: Project | None = None, frame_ms: float = 10.0) -> list[Note]:
    """Real audio-to-MIDI monophonic transcription using librosa pyin.

    0Hz/unvoiced frames are masked, octave artifacts are corrected, and note boundaries
    are quantized to the project grid rather than accumulating drift.
    """
    try:
        import librosa  # type: ignore
    except ImportError as exc:
        raise RuntimeError("audio-to-MIDI requires optional dependency librosa") from exc
    project = project or Project()
    try:
        info = probe_audio_file(Path(audio_path), decode_exact=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        info = None  # unprobeable input: let librosa report the decode error
    if info:
        check_decode_budget(audio_path, info["frames"], info["sample_rate"], info["channels"])
    y, sr = librosa.load(str(audio_path), sr=None, mono=True)
    hop = max(1, int(sr * frame_ms / 1000.0))
    actual_frame_seconds = hop / float(sr)
    actual_frame_ms = actual_frame_seconds * 1000.0
    f0, voiced, _ = librosa.pyin(
        y,
        fmin=librosa.note_to_hz("F2"),
        fmax=librosa.note_to_hz("C6"),
        sr=sr,
        frame_length=2048,
        hop_length=hop,
    )
    f0 = np.asarray(f0, dtype=float)
    f0[~np.asarray(voiced, dtype=bool)] = np.nan
    f0 = correct_octave_errors(f0)
    midi = np.full(len(f0), np.nan)
    finite = np.isfinite(f0)
    midi[finite] = [hz_to_midi(x) for x in f0[finite]]
    rounded = np.round(midi).astype(float)
    notes: list[Note] = []
    start = None
    current = None
    min_frames = max(2, int(round(60 / actual_frame_ms)))
    for i, value in enumerate(rounded):
        if not np.isfinite(value):
            value = np.nan
        pitch = int(value) if np.isfinite(value) else None
        if pitch != current:
            if current is not None and start is not None and i - start >= min_frames:
                s = project.seconds_to_ticks(start * actual_frame_seconds)
                e = project.seconds_to_ticks(i * actual_frame_seconds)
                points = pitch_points_from_midi(midi[start:i], current, actual_frame_ms, hop_samples=hop, sample_rate=sr)
                notes.append(Note(start_ticks=s, duration_ticks=max(1, e - s), pitch=current, lyric="", pitch_curve=points))
            start = i if pitch is not None else None
            current = pitch
    if current is not None and start is not None and len(rounded) - start >= min_frames:
        s = project.seconds_to_ticks(start * actual_frame_seconds)
        e = project.seconds_to_ticks(len(rounded) * actual_frame_seconds)
        points = pitch_points_from_midi(midi[start:len(rounded)], current, actual_frame_ms, hop_samples=hop, sample_rate=sr)
        notes.append(Note(start_ticks=s, duration_ticks=max(1, e - s), pitch=current, lyric="", pitch_curve=points))
    return notes


_WINDOWS_DLL_DIR_HANDLES: list[object] = []


def preload_ctranslate2_cuda_libraries() -> None:
    """Expose pip-installed NVIDIA runtime libraries to ctranslate2's dynamic loader."""
    try:
        import ctranslate2

        site_packages = Path(ctranslate2.__file__).resolve().parents[1]
        if is_windows():
            path_entries = [item for item in os.environ.get("PATH", "").split(os.pathsep) if item]
            add_dll_directory = getattr(os, "add_dll_directory", None)
            candidates = (
                site_packages / "nvidia" / "cuda_runtime" / "bin",
                site_packages / "nvidia" / "cublas" / "bin",
                site_packages / "nvidia" / "cudnn" / "bin",
                site_packages / "torch" / "lib",
            )
            for directory in candidates:
                if not directory.is_dir():
                    continue
                if callable(add_dll_directory):
                    _WINDOWS_DLL_DIR_HANDLES.append(add_dll_directory(str(directory)))
                text_dir = str(directory)
                if text_dir not in path_entries:
                    path_entries.insert(0, text_dir)
            os.environ["PATH"] = os.pathsep.join(path_entries)
            return

        import ctypes

        root = site_packages / "nvidia"
        for relative in (
            "cuda_runtime/lib/libcudart.so.12",
            "cublas/lib/libcublasLt.so.12",
            "cublas/lib/libcublas.so.12",
        ):
            library = root / relative
            if library.exists():
                ctypes.CDLL(str(library), mode=ctypes.RTLD_GLOBAL)
    except Exception:
        pass


@lru_cache(maxsize=4)
def _whisper_model(model_name: str, device: str, compute_type: str):
    """Load and cache the local faster-whisper model."""
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as exc:
        raise RuntimeError("lyric transcription requires optional dependency faster-whisper") from exc
    preload_ctranslate2_cuda_libraries()
    return WhisperModel(model_name, device=device, compute_type=compute_type)


def release_cached_transcription_models() -> None:
    """Release cached ASR model objects so explicit memory unloading is truthful."""
    _whisper_model.cache_clear()
    gc.collect()


def whisper_audio_input(audio_path: Path) -> np.ndarray:
    """Decode speech audio to mono 16kHz float32 without faster-whisper's PyAV path."""
    audio, sample_rate = read_audio(audio_path)
    mono = np.asarray(audio, dtype=np.float32)
    if mono.ndim > 1:
        mono = mono.mean(axis=1)
    if sample_rate != 16000:
        mono = resample_linear(mono, sample_rate, 16000)
    return np.ascontiguousarray(mono, dtype=np.float32)


def _transcribe_lyric_words_in_process(audio_path: Path, language: str = "auto") -> tuple[list[dict[str, float | str]], str]:
    """Transcribe lyrics in the current process; callers use the isolated wrapper.

    The returned words are evidence from the uploaded vocal itself. No lyric is invented
    or replaced with a placeholder when recognition fails.
    """
    model_name = env_get("BDF_STUDIO_WHISPER_MODEL", "small")
    device = env_get("BDF_STUDIO_WHISPER_DEVICE", "auto")
    compute_type = env_get("BDF_STUDIO_WHISPER_COMPUTE_TYPE", "default")
    model = _whisper_model(model_name, device, compute_type)
    segments, info = model.transcribe(
        whisper_audio_input(audio_path),
        language=None if language == "auto" else language,
        word_timestamps=True,
    )
    words: list[dict[str, float | str]] = []
    rejected_low_confidence = 0
    max_no_speech = float(env_get("BDF_STUDIO_ASR_MAX_NO_SPEECH", "0.6"))
    min_avg_logprob = float(env_get("BDF_STUDIO_ASR_MIN_AVG_LOGPROB", "-0.8"))
    min_word_probability = float(env_get("BDF_STUDIO_ASR_MIN_WORD_PROBABILITY", "0.2"))
    for segment in list(segments):
        no_speech = float(getattr(segment, "no_speech_prob", 0.0) or 0.0)
        avg_logprob = float(getattr(segment, "avg_logprob", 0.0) or 0.0)
        # Sung vocals often trip Whisper's non-speech detector; reject them only
        # when the decode confidence is weak as well.
        segment_rejected = no_speech > max_no_speech and avg_logprob < min_avg_logprob
        for word in segment.words or []:
            text = str(word.word).strip()
            probability = getattr(word, "probability", None)
            low_confidence = probability is not None and float(probability) < min_word_probability
            if segment_rejected or low_confidence:
                if text:
                    rejected_low_confidence += 1
                continue
            if not text or word.start is None or word.end is None or word.end <= word.start:
                continue
            words.append({
                "text": text,
                "start": float(word.start),
                "end": float(word.end),
                "probability": float(probability) if probability is not None else 1.0,
                "no_speech_probability": no_speech,
                "avg_logprob": float(getattr(segment, "avg_logprob", 0.0) or 0.0),
            })
    if not words:
        if rejected_low_confidence:
            raise RuntimeError("ASR produced only low-confidence lyric hypotheses; refusing unreliable lyric assignment")
        raise RuntimeError("ASR produced no timestamped lyrics; refusing placeholder substitution")
    return words, str(getattr(info, "language", language) or language)


def _whisper_cuda_would_be_used(device: str) -> bool:
    normalized = device.strip().lower()
    if normalized.startswith(("cuda", "gpu")):
        return True
    if normalized != "auto":
        return False
    from bdf_studio.core.engine_env import is_isolated_engine_python, probe_engine_env
    from bdf_studio.engines.vram import query_cuda_visible_nvidia_gpu

    if is_isolated_engine_python():
        info = probe_engine_env()
        return (
            query_cuda_visible_nvidia_gpu() is not None
            and bool(info.get("modules", {}).get("ctranslate2"))
            and not bool(info.get("ctranslate2_cuda_missing"))
        )
    try:
        import ctranslate2  # type: ignore

        return bool(ctranslate2.get_cuda_device_count())
    except Exception:
        return False


def transcribe_lyric_words(audio_path: Path, language: str = "auto") -> tuple[list[dict[str, float | str]], str]:
    """Transcribe lyrics without keeping a CUDA context captive in the API process.

    CUDA-backed ctranslate2 releases model weights when the object is dropped, but its
    primary CUDA context remains resident until process exit. Run that mode in a
    short-lived child so explicit memory unloading can return the server process to its
    baseline. CPU transcription keeps the cheaper in-process cache.
    """
    from bdf_studio.core.engine_env import (
        engine_python_executable,
        engine_subprocess_env,
        is_isolated_engine_python,
    )

    model_name = env_get("BDF_STUDIO_WHISPER_MODEL", "small")
    device = env_get("BDF_STUDIO_WHISPER_DEVICE", "auto")
    compute_type = env_get("BDF_STUDIO_WHISPER_COMPUTE_TYPE", "default")
    policy = env_get("BDF_STUDIO_WHISPER_SUBPROCESS", "auto").strip().lower()
    force_isolated_env = is_isolated_engine_python()
    if force_isolated_env:
        isolated = True
    elif policy in {"0", "false", "no", "off"}:
        isolated = False
    elif policy in {"1", "true", "yes", "on"}:
        isolated = True
    else:
        isolated = _whisper_cuda_would_be_used(device)
    if not isolated:
        return _transcribe_lyric_words_in_process(audio_path, language)

    with tempfile.TemporaryDirectory(prefix="bdf-studio-whisper-") as tmp:
        payload_path = Path(tmp) / "words.json"
        env = engine_subprocess_env(include_cache_dirs=True) if force_isolated_env else os.environ.copy()
        env.update(
            {
                "BDF_STUDIO_WHISPER_MODEL": model_name,
                "BDF_STUDIO_WHISPER_DEVICE": device,
                "BDF_STUDIO_WHISPER_COMPUTE_TYPE": compute_type,
                "PYTHONIOENCODING": "utf-8",
            }
        )
        cmd = [
            engine_python_executable(),
            "-m",
            "bdf_studio.importers.audio",
            "--transcribe-words",
            str(audio_path),
            "--language",
            language,
            "--output",
            str(payload_path),
        ]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False, **subprocess_no_window_kwargs())
        if proc.returncode != 0 or not payload_path.exists():
            detail = (proc.stderr or proc.stdout or "transcription worker exited without output").strip()[-1000:]
            raise RuntimeError(f"isolated lyric transcription failed: {detail}")
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        return list(payload["words"]), str(payload["language"])


def _transcription_worker_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transcribe-words", required=True)
    parser.add_argument("--language", default="auto")
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    words, language = _transcribe_lyric_words_in_process(Path(args.transcribe_words), args.language)
    Path(args.output).write_text(json.dumps({"words": words, "language": language}, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(_transcription_worker_main())


def _joined_lyric(tokens: list[str], language: str) -> str:
    if language in {"zh", "yue", "ja"}:
        return "".join(token.strip() for token in tokens)
    return " ".join(token.strip() for token in tokens if token.strip())


def assign_lyrics_to_notes(notes: list[Note], words: list[dict[str, float | str]], project: Project, language: str) -> int:
    """Assign each ASR word once to the note with maximum temporal overlap.

    Stable pitch onset/offset often misses the exact vocal onset by a small amount, so a
    non-overlapping word may attach to the nearest note within 300ms. Words outside that
    tolerance remain unassigned rather than being forced onto the wrong melody.
    """
    if not notes or not words:
        return 0
    assignments: list[list[str]] = [[] for _ in notes]
    note_times = []
    for note in notes:
        start = project.ticks_to_seconds(note.start_ticks)
        end = project.ticks_to_seconds(note.start_ticks + note.duration_ticks)
        note_times.append((start, end))
    assigned = 0
    for word in sorted(words, key=lambda item: float(item["start"])):
        word_start = float(word["start"])
        word_end = float(word["end"])
        overlaps = [max(0.0, min(end, word_end) - max(start, word_start)) for start, end in note_times]
        index = max(range(len(notes)), key=lambda i: overlaps[i])
        if overlaps[index] <= 0.0:
            center = (word_start + word_end) / 2.0
            distances = [
                0.0 if start <= center <= end else min(abs(center - start), abs(center - end))
                for start, end in note_times
            ]
            nearest = min(range(len(notes)), key=lambda i: distances[i])
            if distances[nearest] <= 0.3:
                index = nearest
            else:
                continue
        assignments[index].append(str(word["text"]))
        assigned += 1
    for note, tokens in zip(notes, assignments, strict=False):
        note.lyric = _joined_lyric(tokens, language)
    return assigned


def transcribe_lyrics(audio_path: Path, language: str = "auto") -> str:
    """Transcribe real lyrics with faster-whisper; never returns placeholder syllables."""
    words, detected_language = transcribe_lyric_words(audio_path, language)
    return _joined_lyric([str(word["text"]) for word in words], detected_language)

def project_from_audio(audio_path: Path, title: str | None = None) -> Project:
    """Build a vocal project from real monophonic audio and local ASR evidence.

    Both pitch transcription and lyric alignment must succeed. Missing or unaligned
    lyrics remain blank only at the note level when some words align; total alignment
    failure is loud rather than substituted with placeholders.
    """
    project = Project(title=title or audio_path.stem or "Imported Audio")
    track = project.add_track(Track(name="Imported Vocal", color="#7c5cff"))
    track.notes = audio_to_midi_notes(audio_path, project)
    track.notes.sort(key=lambda note: (note.start_ticks, note.pitch))
    if not track.notes:
        raise RuntimeError("no stable monophonic pitch contour found; refusing fabricated notes")
    words, detected_language = transcribe_lyric_words(audio_path)
    assigned = assign_lyrics_to_notes(track.notes, words, project, detected_language)
    if not assigned:
        raise RuntimeError("ASR lyrics could not be aligned to the transcribed melody; refusing fabricated lyric placement")
    track.language = detected_language
    validate_project(project)
    return project
