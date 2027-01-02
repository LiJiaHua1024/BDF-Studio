"""Real local Piper neural speech synthesis adapter."""

import argparse
import importlib.util
import json
import math
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import numpy as np
import soundfile as sf

from bdf_studio.core.audio import read_audio, true_peak_db
from bdf_studio.core.engine_env import (
    engine_python_executable,
    engine_subprocess_env,
    is_isolated_engine_python,
    probe_engine_env,
)
from bdf_studio.core.platform_utils import atomic_replace, utf8_subprocess_env
from bdf_studio.core.speech import parse_speech_script
from bdf_studio.engines.downloader import ensure_huggingface_hub_compat
from bdf_studio.engines.processes import (
    CancellationToken,
    JobCancelled,
    run_cancellable,
)

TRUE_PEAK_QUANTIZATION_MARGIN_DB = 0.05


def apply_true_peak_ceiling(path: Path, ceiling_dbtp: float = -1.0) -> None:
    """Apply broadband gain only when PCM speech exceeds the true-peak ceiling."""
    audio, sample_rate = read_audio(path)
    if audio.size and not np.isfinite(audio).all():
        raise RuntimeError("Piper speech audio contains non-finite samples")
    measured = true_peak_db(audio, sample_rate)
    if not math.isfinite(measured):
        raise RuntimeError("Piper speech true-peak measurement is non-finite")
    if measured <= ceiling_dbtp:
        return
    # Leave headroom for PCM_24 quantization and re-measured inter-sample peaks so
    # the file read back from disk still satisfies the requested ceiling strictly.
    target_dbtp = ceiling_dbtp - TRUE_PEAK_QUANTIZATION_MARGIN_DB
    gain = 10.0 ** ((target_dbtp - measured) / 20.0)
    temp_path = path.with_name(f".{path.stem}.{uuid.uuid4().hex}.tmp{path.suffix or '.wav'}")
    try:
        sf.write(str(temp_path), audio * gain, sample_rate, subtype="PCM_24")
        atomic_replace(temp_path, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


_PIPER_ZH_REQUIRED_MODULES = ("unicode_rbnf", "sentence_stream", "transformers", "g2pw")


def _missing_piper_zh_dependencies() -> list[str]:
    missing: list[str] = []
    for mod in _PIPER_ZH_REQUIRED_MODULES:
        try:
            present = importlib.util.find_spec(mod) is not None
        except (ImportError, AttributeError, ValueError):
            present = False
        if not present:
            missing.append(mod)
    return missing


def _missing_piper_zh_dependencies_in_engine_env() -> list[str]:
    if not is_isolated_engine_python():
        return _missing_piper_zh_dependencies()
    modules = probe_engine_env().get("modules") or {}
    return [mod for mod in _PIPER_ZH_REQUIRED_MODULES if not bool(modules.get(mod))]


class PiperSpeechEngine:
    """Synthesize speech with official open Piper ONNX voices downloaded without keys."""

    def __init__(self, voices_root: Path):
        self.voices_root = Path(voices_root)
        self.voices_root.mkdir(parents=True, exist_ok=True)
        self._voices: dict[str, object] = {}

    @staticmethod
    def availability_error() -> str | None:
        try:
            import piper_tts  # noqa: F401
        except Exception:
            return "Piper speech runtime is missing; install BDF Studio dependencies including piper-tts"
        return None

    def _download_voice(self, voice_id: str, cancellation: CancellationToken | None = None) -> None:
        command = [sys.executable, "-m", "piper_tts.download_voices", voice_id, "--download-dir", str(self.voices_root)]
        try:
            completed = run_cancellable(
                command,
                token=cancellation,
                env=utf8_subprocess_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Piper voice '{voice_id}' download timed out") from exc
        if completed.returncode != 0:
            from bdf_studio.core.desktop_logging import redact_log_text

            raw_err = (completed.stderr or completed.stdout or "").strip()
            lines = [ln.strip() for ln in raw_err.splitlines() if ln.strip() and not ln.strip().startswith(("File ", "Traceback"))]
            summary = redact_log_text(lines[-1])[:300] if lines else f"Piper voice '{voice_id}' download failed"
            raise RuntimeError(f"Piper voice '{voice_id}' download failed: {summary}")

    def _should_delegate_zh_to_engine_env(self, voice_id: str) -> bool:
        if not str(voice_id).startswith("zh_"):
            return False
        if not _missing_piper_zh_dependencies():
            return False
        if not is_isolated_engine_python():
            return False
        return not _missing_piper_zh_dependencies_in_engine_env()

    def _synthesize_zh_isolated(
        self,
        voice_id: str,
        text: str,
        speed: float,
        cancellation: CancellationToken | None = None,
    ) -> tuple[np.ndarray, int]:
        model = self.voices_root / f"{voice_id}.onnx"
        config = self.voices_root / f"{voice_id}.onnx.json"
        if not model.exists() or not config.exists():
            self._download_voice(voice_id, cancellation)
        if not model.exists() or not config.exists():
            raise RuntimeError(f"Piper voice '{voice_id}' download did not produce model/config files")
        with tempfile.TemporaryDirectory(prefix="bdf-studio-piper-zh-") as tmp:
            req_path = Path(tmp) / "request.json"
            out_wav = Path(tmp) / "turn.wav"
            req_path.write_text(
                json.dumps(
                    {
                        "voice_id": voice_id,
                        "voices_root": str(self.voices_root),
                        "text": text,
                        "speed": float(speed),
                        "output_wav": str(out_wav),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            cmd = [
                engine_python_executable(),
                "-m",
                "bdf_studio.engines.speech",
                "--synthesize-json",
                str(req_path),
            ]
            completed = run_cancellable(
                cmd,
                token=cancellation,
                env=engine_subprocess_env(include_cache_dirs=True),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
            )
            if completed.returncode != 0 or not out_wav.is_file():
                from bdf_studio.core.desktop_logging import redact_log_text

                detail = (completed.stderr or completed.stdout or "isolated Chinese speech synthesis failed").strip()[-500:]
                raise RuntimeError(f"Piper Chinese speech synthesis failed: {redact_log_text(detail)}")
            audio, sample_rate = read_audio(out_wav)
            mono = np.asarray(audio, dtype=np.float32)
            if mono.ndim > 1:
                mono = mono.mean(axis=1)
            return mono, int(sample_rate)

    def _synthesize_turn_audio(
        self,
        voice_id: str,
        text: str,
        speed: float,
        cancellation: CancellationToken | None = None,
    ) -> tuple[np.ndarray, int]:
        speed_val = float(speed)
        if not math.isfinite(speed_val) or speed_val <= 0.0:
            raise ValueError("speech speed must be a finite positive number")
        if self._should_delegate_zh_to_engine_env(voice_id):
            return self._synthesize_zh_isolated(voice_id, text, speed_val, cancellation)
        from piper_tts import SynthesisConfig

        voice = self._load_voice(voice_id, cancellation)
        config = SynthesisConfig(length_scale=1.0 / speed_val, sentence_silence=0.16)
        chunks = []
        for chunk in voice.synthesize(text, config):
            if cancellation is not None and cancellation.cancelled:
                raise JobCancelled("render job cancelled")
            chunks.append(chunk)
        arrays = [np.asarray(chunk.audio_float_array, dtype=np.float32) for chunk in chunks if len(chunk.audio_float_array)]
        if not arrays:
            raise RuntimeError("Piper produced no audio for speech turn")
        return np.concatenate(arrays), int(chunks[0].sample_rate)

    def _load_voice(self, voice_id: str, cancellation: CancellationToken | None = None):
        try:
            from piper_tts import PiperVoice
        except Exception as exc:
            raise RuntimeError("Piper speech runtime is missing; install BDF Studio dependencies including piper-tts") from exc
        if voice_id in self._voices:
            return self._voices[voice_id]
        if str(voice_id).startswith("zh_"):
            missing_zh = _missing_piper_zh_dependencies()
            if missing_zh:
                raise RuntimeError(
                    f"Piper Chinese voice '{voice_id}' requires optional dependencies (missing: {', '.join(missing_zh)}); "
                    'install them with `pip install -e ".[speech-zh]"` (on NVIDIA GPU systems, follow with '
                    "`python scripts/bootstrap_models.py --ensure-ort-gpu` so g2pW does not leave CPU onnxruntime active)"
                )
            ensure_huggingface_hub_compat()
        model = self.voices_root / f"{voice_id}.onnx"
        config = self.voices_root / f"{voice_id}.onnx.json"
        if not model.exists() or not config.exists():
            self._download_voice(voice_id, cancellation)
        if not model.exists() or not config.exists():
            raise RuntimeError(f"Piper voice '{voice_id}' download did not produce model/config files")
        loaded = PiperVoice.load(model, config_path=config, use_cuda=False, download_dir=self.voices_root)
        self._voices[voice_id] = loaded
        return loaded

    def synthesize(
        self,
        output_path: Path,
        script: str,
        default_voice: str,
        speed: float = 1.0,
        cancellation: CancellationToken | None = None,
        progress=None,
    ) -> Path:
        """Synthesize a validated multi-speaker script to one 44.1kHz PCM WAV."""
        availability = self.availability_error()
        if availability:
            raise RuntimeError(availability)
        try:
            from piper_tts import SynthesisConfig  # noqa: F401
        except Exception as exc:
            raise RuntimeError(
                "Piper speech runtime is missing; install BDF Studio dependencies including piper-tts"
            ) from exc
        segments = parse_speech_script(script, default_voice)
        availability = self.availability_error()
        if availability:
            raise RuntimeError(availability)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_files: list[Path] = []
        try:
            for index, segment in enumerate(segments):
                if cancellation is not None and cancellation.cancelled:
                    raise JobCancelled("render job cancelled")
                samples, sample_rate = self._synthesize_turn_audio(segment.voice, segment.text, speed, cancellation)
                if not np.isfinite(samples).all():
                    raise RuntimeError(f"Piper synthesized non-finite audio for speaker turn {index + 1}")
                if not np.max(np.abs(samples)) > 1e-4:
                    raise RuntimeError(f"Piper produced silent audio for speaker turn {index + 1}")
                temporary = output_path.with_name(f".{output_path.stem}.segment{index}-{time.time_ns()}-{uuid.uuid4().hex[:8]}.wav")
                sf.write(str(temporary), samples, sample_rate, subtype="PCM_24")
                temporary_files.append(temporary)
                if progress is not None:
                    progress(0.15 + 0.65 * ((index + 1) / len(segments)), f"synthesized speech turn {index + 1}/{len(segments)}")

            command = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
            for temporary in temporary_files:
                command.extend(["-i", str(temporary)])
            labels = []
            filters = []
            for index in range(len(temporary_files)):
                filters.append(f"[{index}:a]aresample=44100[a{index}]")
                labels.append(f"[a{index}]")
            filters.append("".join(labels) + f"concat=n={len(temporary_files)}:v=0:a=1[out]")
            staged_output = output_path.with_name(f".{output_path.stem}.staged-{uuid.uuid4().hex[:8]}.wav")
            temporary_files.append(staged_output)
            command.extend(["-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "pcm_s24le", str(staged_output)])
            try:
                completed = run_cancellable(
                    command,
                    cancellation,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("speech concatenation timed out") from exc
            if completed.returncode != 0 or not staged_output.exists() or staged_output.stat().st_size <= 44:
                raise RuntimeError((completed.stderr or "speech concatenation failed").strip())
            audio, sample_rate = read_audio(staged_output)
            if sample_rate != 44100 or len(audio) == 0 or not np.max(np.abs(audio)) > 1e-4:
                raise RuntimeError("Piper speech output is missing, silent, or not 44.1kHz PCM")
            apply_true_peak_ceiling(staged_output)
            atomic_replace(staged_output, output_path)
            return output_path
        finally:
            for temporary in temporary_files:
                temporary.unlink(missing_ok=True)


    def synthesize_row_segment(self, row, cancellation: CancellationToken | None = None) -> tuple["np.ndarray", int]:
        """Synthesize one validated storyboard row to a raw float32 mono array at the voice rate."""
        availability = self.availability_error()
        if availability:
            raise RuntimeError(availability)
        try:
            from piper_tts import SynthesisConfig  # noqa: F401
        except Exception as exc:
            raise RuntimeError(
                "Piper speech runtime is missing; install BDF Studio dependencies including piper-tts"
            ) from exc
        speed_val = float(row.speed)
        if not math.isfinite(speed_val) or speed_val <= 0.0:
            raise ValueError("speech row speed must be a finite positive number")
        samples, sample_rate = self._synthesize_turn_audio(row.voice, row.text, speed_val, cancellation)
        if not np.isfinite(samples).all():
            raise RuntimeError("Piper synthesized non-finite audio for this speech row")
        if not np.max(np.abs(samples)) > 1e-4:
            raise RuntimeError("Piper produced silent audio for this speech row")
        return samples, sample_rate

    def synthesize_storyboard(
        self,
        output_path: Path,
        rows,
        cancellation: CancellationToken | None = None,
        progress=None,
    ) -> Path:
        """Synthesize validated storyboard rows with per-row speed/pitch and exact pause concatenation.

        Per-row pitch is real Rubber Band post-processing of that row's segment before
        assembly. Pauses are exact sample-count silence inserted between rows; the final
        row's pause value never inflates the concatenated duration.
        """
        availability = self.availability_error()
        if availability:
            raise RuntimeError(availability)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_files: list[Path] = []
        try:
            for index, row in enumerate(rows):
                if cancellation is not None and cancellation.cancelled:
                    raise JobCancelled("render job cancelled")
                samples, sample_rate = self.synthesize_row_segment(row, cancellation)
                temporary = output_path.with_name(f".{output_path.stem}.row{index}-{time.time_ns()}-{uuid.uuid4().hex[:8]}.wav")
                sf.write(str(temporary), samples, sample_rate, subtype="PCM_24")
                temporary_files.append(temporary)
                if progress is not None:
                    progress(0.15 + 0.55 * ((index + 1) / len(rows)), f"synthesized speech row {index + 1}/{len(rows)}")

            command = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y"]
            for temporary in temporary_files:
                command.extend(["-i", str(temporary)])
            filters = []
            labels = []
            for index, row in enumerate(rows):
                chain = f"[{index}:a]aresample=44100"
                if abs(float(row.pitch)) > 1e-9:
                    ratio = 2.0 ** (float(row.pitch) / 12.0)
                    chain += f",rubberband=pitch={ratio:.9f}:transients=crisp:formant=preserved:pitchq=quality:channels=together"
                if index < len(rows) - 1 and float(row.pause_after_ms) > 0:
                    pad_frames = int(round(float(row.pause_after_ms) / 1000.0 * 44100))
                    chain += f",apad=pad_len={pad_frames}"
                chain += f"[a{index}]"
                filters.append(chain)
                labels.append(f"[a{index}]")
            filters.append("".join(labels) + f"concat=n={len(rows)}:v=0:a=1[out]")
            staged_output = output_path.with_name(f".{output_path.stem}.staged-{uuid.uuid4().hex[:8]}.wav")
            temporary_files.append(staged_output)
            command.extend(["-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "pcm_s24le", str(staged_output)])
            try:
                completed = run_cancellable(
                    command,
                    cancellation,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("speech storyboard concatenation timed out") from exc
            if completed.returncode != 0 or not staged_output.exists() or staged_output.stat().st_size <= 44:
                raise RuntimeError((completed.stderr or "speech storyboard concatenation failed").strip())
            audio, sample_rate = read_audio(staged_output)
            if sample_rate != 44100 or len(audio) == 0 or not np.max(np.abs(audio)) > 1e-4:
                raise RuntimeError("Piper speech output is missing, silent, or not 44.1kHz PCM")
            apply_true_peak_ceiling(staged_output)
            atomic_replace(staged_output, output_path)
            if progress is not None:
                progress(0.9, "assembled speech storyboard")
            return output_path
        finally:
            for temporary in temporary_files:
                temporary.unlink(missing_ok=True)


def _speech_worker_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Isolated Piper Chinese speech synthesis worker")
    parser.add_argument("--synthesize-json", required=True, help="JSON payload describing one synthesis turn")
    args = parser.parse_args(argv)
    payload = json.loads(Path(args.synthesize_json).read_text(encoding="utf-8"))
    engine = PiperSpeechEngine(Path(payload["voices_root"]))
    samples, sample_rate = engine._synthesize_turn_audio(
        str(payload["voice_id"]),
        str(payload["text"]),
        float(payload.get("speed", 1.0)),
    )
    out_wav = Path(payload["output_wav"])
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), samples, int(sample_rate), subtype="PCM_24")
    return 0


if __name__ == "__main__":
    raise SystemExit(_speech_worker_main())
