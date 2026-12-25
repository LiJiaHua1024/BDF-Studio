"""Explicit CI-only deterministic synthesis fixtures.

This module is never a production engine. `EngineFactory` refuses to construct it unless
BDF_STUDIO_CI_SYNTH_FIXTURE=1 is present, and every rendered file metadata/diagnostic marks
it as a fixture. It exists only so CPU sandboxes can verify orchestration, invariants,
API plumbing, and UI behavior without pretending to be SoulX-Singer or ACE-Step.
"""


from __future__ import annotations

import hashlib
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from bdf_studio.core.models import Project, Track
from bdf_studio.core.pitch import midi_to_hz, pitch_envelope_state, vibrato_envelope
from bdf_studio.core.platform_utils import env_get
from bdf_studio.engines.acestep import ACESTEP_INSTRUMENT_TRACK_NAMES, ACESTEP_TRACK_NAMES
from bdf_studio.engines.processes import JobCancelled

FIXTURE_ENV = "BDF_STUDIO_CI_SYNTH_FIXTURE"


def fixture_enabled() -> bool:
    return env_get(FIXTURE_ENV) == "1"


def require_fixture_enabled() -> None:
    if not fixture_enabled():
        raise RuntimeError("CI synthesis fixture requires BDF_STUDIO_CI_SYNTH_FIXTURE=1")


def write_fixture_wav(path: Path, samples: np.ndarray, sample_rate: int = 24000) -> Path:
    require_fixture_enabled()
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), samples.astype(np.float32), sample_rate, subtype="PCM_16")
    return path


class FixtureVocalEngine:
    def render_score(self, project: Project, track: Track, output_path: Path, reference_voice=None, cancellation=None, progress=None, continuation_seed=None, keep_preroll_s: float = 0.0) -> Path:
        require_fixture_enabled()
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("render job cancelled")
        delay = float(env_get("BDF_STUDIO_CI_FIXTURE_DELAY_SECONDS", "0") or 0)
        if progress:
            progress(0.12, "fixture vocal synthesis stage")
        failure_file = env_get("BDF_STUDIO_CI_FIXTURE_FAIL_VOCAL_FILE", "")
        if failure_file and Path(failure_file).exists():
            raise RuntimeError("explicit CI vocal render failure requested")
        if delay > 0:
            deadline = time.time() + delay
            while time.time() < deadline:
                if cancellation is not None and cancellation.cancelled:
                    raise JobCancelled("render job cancelled")
                time.sleep(min(0.05, deadline - time.time()))
        sr = 24000
        kept = max(0.0, min(0.1, float(keep_preroll_s)))
        preroll_samples = int(round(kept * sr))
        total = max(1, int(project.ticks_to_seconds(project.duration_ticks() + project.ppq) * sr))
        out = np.zeros(preroll_samples + total, dtype=np.float32)
        automation_points = sorted(track.automation.pitch_cents, key=lambda point: point.ticks)
        for note in track.sorted_notes():
            start = int(project.ticks_to_seconds(note.start_ticks) * sr)
            end = min(total, int(project.ticks_to_seconds(note.end_ticks) * sr))
            if end <= start:
                continue
            t = np.arange(end - start) / sr
            absolute_seconds = start / sr + t
            duration_ms = max(1e-9, (end - start) / sr * 1000.0)
            offset_ms = t * 1000.0
            handle_points = sorted(note.pitch_curve, key=lambda point: point.offset_ms)
            if handle_points:
                cents = np.interp(
                    offset_ms,
                    np.array([point.offset_ms for point in handle_points], dtype=np.float64),
                    np.array([point.cents for point in handle_points], dtype=np.float64),
                )
            else:
                cents = np.zeros(len(t), dtype=np.float64)
            if note.vibrato:
                envelope = np.array([vibrato_envelope(note, float(value), duration_ms) for value in offset_ms], dtype=np.float64)
                cents = cents + max(0.0, min(2.0, note.pitch_modulation)) * envelope * note.vibrato.depth_cents * np.sin(2.0 * np.pi * note.vibrato.frequency_hz * offset_ms / 1000.0 + note.vibrato.phase)
            voiced_mask = np.ones(len(t), dtype=np.float64)
            if len(automation_points):
                ticks = np.array([project.seconds_to_ticks_float(float(value)) for value in absolute_seconds], dtype=np.float64)
                automation_states = [pitch_envelope_state(automation_points, float(tick), note.pitch) for tick in ticks]
                cents = cents + np.array([state[0] for state in automation_states], dtype=np.float64)
                voiced_mask = np.array([state[1] for state in automation_states], dtype=np.float64)
            instantaneous_f0 = midi_to_hz(note.pitch) * np.power(2.0, cents / 1200.0)
            phase = 2.0 * np.pi * np.cumsum(instantaneous_f0) / sr
            # Harmonic fixture intentionally sounds artificial; it validates control flow only.
            env = np.minimum(1.0, np.linspace(0, 8, len(t))) * np.minimum(1.0, np.linspace(8, 0, len(t)))
            signal = (
                0.30 * np.sin(phase)
                + 0.14 * np.sin(2.0 * phase)
                + 0.06 * np.sin(3.0 * phase)
            ) * env * voiced_mask
            out[preroll_samples + start:preroll_samples + end] += signal.astype(np.float32)
        if progress:
            progress(0.82, "writing fixture vocal output")
        return write_fixture_wav(output_path, out, sr)

    def convert_voice(self, source_audio: Path, reference_voice: Path, output_path: Path, cancellation=None, progress=None, pitch_shift: int = 0, auto_shift: bool = False) -> Path:
        require_fixture_enabled()
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("render job cancelled")
        data, sr = sf.read(str(source_audio), always_2d=False)
        # A transparent pass-through would be misleading, so add a clear low-level fixture tremolo.
        mono = np.asarray(data, dtype=np.float32)
        if mono.ndim > 1:
            mono = mono.mean(axis=1)
        shift = int(pitch_shift)
        if auto_shift and shift == 0:
            try:
                import librosa

                def median_f0(audio):
                    f0 = librosa.yin(np.asarray(audio, dtype=np.float32), fmin=50, fmax=1000, sr=sr)
                    voiced = f0[np.isfinite(f0) & (f0 > 0)]
                    return float(np.median(voiced)) if len(voiced) else 0.0

                ref_data, ref_sr = sf.read(str(reference_voice), always_2d=False)
                ref = np.asarray(ref_data, dtype=np.float32)
                if ref.ndim > 1:
                    ref = ref.mean(axis=1)
                if ref_sr != sr:
                    ref = librosa.resample(ref, orig_sr=ref_sr, target_sr=sr)
                source_median = median_f0(mono)
                reference_median = median_f0(ref)
                if source_median > 0 and reference_median > 0:
                    shift = int(round(12.0 * np.log2(reference_median / source_median)))
            except Exception:
                shift = 0
        fixture = mono
        if shift:
            try:
                import librosa

                fixture = librosa.effects.pitch_shift(np.asarray(mono, dtype=np.float32), sr=sr, n_steps=shift)
            except Exception:
                fixture = mono
        t = np.arange(len(fixture)) / sr
        fixture = fixture * (0.8 + 0.2 * np.sin(2 * np.pi * 5 * t))
        if progress:
            progress(0.82, "writing fixture conversion output")
        return write_fixture_wav(output_path, fixture, sr)


class FixtureMusicEngine:
    def vocal_to_bgm(self, vocal_audio: Path, output_path: Path, caption: str, duration: float, bpm: float, cancellation=None, progress=None, track_classes=None) -> Path:
        require_fixture_enabled()
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("render job cancelled")
        sr = 48000
        n = int(max(1.0, duration) * sr)
        t = np.arange(n) / sr
        beat_hz = bpm / 60.0
        # Sparse rhythm/chord fixture; deliberately not a substitute for ACE-Step.
        chord = 0.08 * np.sin(2 * np.pi * 110 * t) + 0.06 * np.sin(2 * np.pi * 165 * t)
        gate = (np.sin(2 * np.pi * beat_hz * t) > -0.2).astype(np.float32)
        if progress:
            progress(0.82, "writing fixture accompaniment output")
        return write_fixture_wav(output_path, chord * gate, sr)

    def instrument_layer(self, source_audio: Path, output_path: Path, track_name: str, caption: str, duration: float, bpm: float, lyrics: str = "", custom_instrument: str | None = None, repaint_start_s: float | None = None, repaint_end_s: float | None = None, cancellation=None, progress=None) -> Path:
        require_fixture_enabled()
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("render job cancelled")
        sr = 48000
        n = int(max(0.25, duration) * sr)
        t = np.arange(n) / sr
        beat_hz = bpm / 60.0
        name = (custom_instrument or track_name).lower()
        # Make separate candidate jobs audibly distinguishable in deterministic CI without
        # pretending that this sparse synthetic output represents neural ACE-Step quality.
        candidate_shift = int.from_bytes(hashlib.sha256(f"{output_path.parent.name}/{output_path.stem}".encode()).digest()[:2], "big") / 65535.0 - 0.5
        if name == "drums" or name == "percussion":
            gate = (np.sin(2 * np.pi * beat_hz * t) > 0.35).astype(np.float32)
            audio = 0.11 * np.sign(np.sin(2 * np.pi * 190 * t)) * gate
        elif name == "bass":
            audio = 0.11 * np.sin(2 * np.pi * (82.5 + candidate_shift * 3.0) * t) * (np.sin(2 * np.pi * beat_hz * t) > -0.4)
        elif name in {"vocals", "backing_vocals"}:
            vibrato = 1.0 + 0.006 * np.sin(2 * np.pi * 5.0 * t)
            audio = 0.09 * np.sin(2 * np.pi * (220.0 + candidate_shift * 8.0) * np.cumsum(vibrato) / sr) * (np.sin(2 * np.pi * beat_hz * 0.5 * t) > -0.55)
        else:
            semitone = (ACESTEP_INSTRUMENT_TRACK_NAMES.index(name) if name in ACESTEP_INSTRUMENT_TRACK_NAMES else 0) * 2
            freq = 220.0 * (2 ** ((semitone + candidate_shift) / 12.0))
            audio = 0.08 * np.sin(2 * np.pi * freq * t) * (np.sin(2 * np.pi * beat_hz * 0.5 * t) > -0.55)
        if progress:
            progress(0.82, "writing fixture instrument layer output")
        return write_fixture_wav(output_path, np.asarray(audio, dtype=np.float32), sr)

    def text_to_music(self, output_path: Path, caption: str, duration: float, bpm: float, lyrics: str = "[Instrumental]", cancellation=None, progress=None) -> Path:
        require_fixture_enabled()
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("render job cancelled")
        delay = float(env_get("BDF_STUDIO_CI_FIXTURE_DELAY_SECONDS", "0") or 0)
        if delay > 0:
            deadline = time.time() + delay
            while time.time() < deadline:
                if cancellation is not None and cancellation.cancelled:
                    raise JobCancelled("render job cancelled")
                time.sleep(min(0.05, deadline - time.time()))
        sr = 48000
        n = int(max(1.0, duration) * sr)
        t = np.arange(n) / sr
        beat_hz = bpm / 60.0
        bass = 0.09 * np.sin(2 * np.pi * 82.5 * t)
        harmony = 0.06 * np.sin(2 * np.pi * 220 * t) + 0.035 * np.sin(2 * np.pi * 330 * t)
        gate = (np.sin(2 * np.pi * beat_hz * t) > -0.35).astype(np.float32)
        if progress:
            progress(0.82, "writing fixture instrumental output")
        return write_fixture_wav(output_path, (bass + harmony) * gate, sr)


    def extract_stem(self, source_audio: Path, output_path: Path, track_name: str, cancellation=None, progress=None) -> Path:
        require_fixture_enabled()
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("render job cancelled")
        info = sf.info(str(source_audio))
        sr = info.samplerate
        n = info.frames
        t = np.arange(n) / sr
        name = track_name.lower()
        index = ACESTEP_TRACK_NAMES.index(name) if name in ACESTEP_TRACK_NAMES else 0
        freq = (160.0 if name in {"vocals", "backing_vocals"} else 90.0 + index * 35.0)
        audio = 0.09 * np.sin(2 * np.pi * freq * t) * (np.sin(2 * np.pi * 2 * t) > -0.6)
        if progress:
            progress(0.82, "writing fixture extracted stem output")
        return write_fixture_wav(output_path, np.asarray(audio, dtype=np.float32), sr)


    def cover_generate(self, source_audio: Path, output_path: Path, caption: str, cover_strength: float, lyrics: str = "", cover_noise_strength: float = 0.0, bpm: int | None = None, keyscale: str = "", cancellation=None, progress=None) -> Path:
        require_fixture_enabled()
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("render job cancelled")
        data, sr = sf.read(str(source_audio), always_2d=True)
        mono = np.mean(data, axis=1).astype(np.float32)
        t = np.arange(len(mono)) / sr
        lyric_shift = (sum((index + 1) * ord(char) for index, char in enumerate((lyrics or "")[:64])) % 29) if lyrics else 0
        noise_strength = max(0.0, min(1.0, float(cover_noise_strength)))
        texture = 0.035 * np.sign(np.sin(2 * np.pi * (330 + lyric_shift) * t)) * (1.0 - float(cover_strength) * 0.5) * (1.0 - noise_strength)
        retention = min(1.0, 0.35 + 0.55 * float(cover_strength) + 0.1 * noise_strength)
        audio = mono * retention + texture.astype(np.float32)
        if progress:
            progress(0.82, "writing fixture cover output")
        return write_fixture_wav(output_path, np.asarray(audio, dtype=np.float32), sr)

    def repaint(self, source_audio: Path, output_path: Path, start_s: float, end_s: float, caption: str, lyrics: str = "", repaint_strength: float = 0.5, cancellation=None, progress=None) -> Path:
        require_fixture_enabled()
        if cancellation is not None and cancellation.cancelled:
            raise JobCancelled("render job cancelled")
        data, sr = sf.read(str(source_audio), always_2d=False)
        audio = np.asarray(data, dtype=np.float32)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        start = int(start_s * sr)
        end = len(audio) if end_s < 0 else min(len(audio), int(end_s * sr))
        if end > start:
            strength = max(0.0, min(1.0, float(repaint_strength)))
            lyric_shift = (sum((index + 1) * ord(char) for index, char in enumerate((lyrics or "")[:64])) % 37) if lyrics else 0
            t = np.arange(end - start) / sr
            replacement = 0.12 * np.sin(2 * np.pi * (220 + lyric_shift) * t)
            audio[start:end] = audio[start:end] * strength + replacement * (1.0 - strength)
        if progress:
            progress(0.82, "writing fixture repaint output")
        return write_fixture_wav(output_path, audio, sr)

def fixture_separate_stems(source_audio: Path, vocal_output: Path, accompaniment_output: Path, progress=None) -> tuple[Path, Path]:
    """Explicit CI-only two-stem orchestration fixture, never production separation."""
    require_fixture_enabled()
    data, sr = sf.read(str(source_audio), always_2d=False)
    mono = np.asarray(data, dtype=np.float32)
    if mono.ndim > 1:
        mono = mono.mean(axis=1)
    if len(mono) < 16:
        raise ValueError("source audio is too short for fixture separation")
    spectrum = np.fft.rfft(mono)
    frequencies = np.fft.rfftfreq(len(mono), 1.0 / sr)
    vocal = np.fft.irfft(spectrum * (frequencies >= 500.0), n=len(mono)).astype(np.float32)
    accompaniment = np.fft.irfft(spectrum * (frequencies < 500.0), n=len(mono)).astype(np.float32)
    if progress:
        progress(0.82, "writing fixture separated stems")
    write_fixture_wav(vocal_output, vocal, sr)
    write_fixture_wav(accompaniment_output, accompaniment, sr)
    return vocal_output, accompaniment_output

class FixtureSpeechEngine:
    """Explicit CI-only speech fixture; production uses real Piper neural TTS."""

    def synthesize(self, output_path: Path, script: str, default_voice: str, speed: float = 1.0, cancellation=None, progress=None) -> Path:
        require_fixture_enabled()
        from bdf_studio.core.speech import parse_speech_script

        segments = parse_speech_script(script, default_voice)
        sr = 44100
        pieces = []
        for index, segment in enumerate(segments):
            if cancellation is not None and cancellation.cancelled:
                raise JobCancelled("render job cancelled")
            duration = max(0.28, min(3.0, len(segment.text) * 0.035 / max(0.5, float(speed))))
            n = max(1, int(sr * duration))
            t = np.arange(n) / sr
            fundamental = 145.0 + index * 55.0
            envelope = np.minimum(1.0, np.linspace(0.0, 8.0, n)) * np.minimum(1.0, np.linspace(8.0, 0.0, n))
            pieces.append((0.12 * envelope * (np.sin(2 * np.pi * fundamental * t) + 0.35 * np.sin(2 * np.pi * fundamental * 2.01 * t))).astype(np.float32))
            pause = np.zeros(int(sr * 0.08), dtype=np.float32)
            pieces.append(pause)
            if progress is not None:
                progress(0.2 + 0.6 * ((index + 1) / len(segments)), f"fixture speech turn {index + 1}/{len(segments)}")
        samples = np.concatenate(pieces)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(output_path), samples, sr, subtype="PCM_24")
        return output_path

    def synthesize_storyboard(self, output_path: Path, rows, cancellation=None, progress=None) -> Path:
        """Row-fixture mirroring real per-row semantics: speed scales duration, pitch shifts the
        fundamental, pause inserts exact sample-count silence between rows only."""
        require_fixture_enabled()
        sr = 44100
        pieces = []
        count = len(rows)
        for index, row in enumerate(rows):
            if cancellation is not None and cancellation.cancelled:
                raise JobCancelled("render job cancelled")
            speed = max(0.5, float(row.speed))
            duration = max(0.28, min(3.0, len(row.text) * 0.035 / speed))
            n = max(1, int(sr * duration))
            t = np.arange(n) / sr
            fundamental = (145.0 + index * 55.0) * (2.0 ** (float(row.pitch) / 12.0))
            envelope = np.minimum(1.0, np.linspace(0.0, 8.0, n)) * np.minimum(1.0, np.linspace(8.0, 0.0, n))
            pieces.append((0.12 * envelope * (np.sin(2 * np.pi * fundamental * t) + 0.35 * np.sin(2 * np.pi * fundamental * 2.01 * t))).astype(np.float32))
            if index < count - 1 and float(row.pause_after_ms) > 0:
                pieces.append(np.zeros(int(round(float(row.pause_after_ms) / 1000.0 * sr)), dtype=np.float32))
            if progress is not None:
                progress(0.2 + 0.6 * ((index + 1) / count), f"fixture speech row {index + 1}/{count}")
        samples = np.concatenate(pieces)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(output_path), samples, sr, subtype="PCM_24")
        return output_path
