"""Bounded local speech-script parsing for BDF Studio Speech Generator."""

import math
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bdf_studio.core.platform_utils import atomic_replace

CURATED_PIPER_VOICES: dict[str, dict[str, str]] = {
    "en_US-lessac-medium": {"language": "en", "label": "Lessac (US English)"},
    "en_US-ryan-medium": {"language": "en", "label": "Ryan (US English)"},
    "en_US-amy-medium": {"language": "en", "label": "Amy (US English)"},
    "zh_CN-huayan-medium": {"language": "zh", "label": "Huayan (Mandarin)"},
    "zh_CN-xiao_ya-medium": {"language": "zh", "label": "Xiao Ya (Mandarin)"},
    "zh_CN-chaowen-medium": {"language": "zh", "label": "Chaowen (Mandarin)"},
}

_MENTION_PATTERN = re.compile(
    r"(?:^|(?<=[\s(\[\"'“‘]))@([A-Za-z]{2}_[A-Za-z]{2}(?:-[A-Za-z0-9_]*)*|[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+){2,})(?![A-Za-z0-9_-])"
)


@dataclass(frozen=True)
class SpeechSegment:
    """One contiguous speaker turn in a parsed speech script."""

    voice: str
    text: str


def normalize_speech_voice(voice: str) -> str:
    """Validate one curated Piper voice id without silently substituting another."""
    normalized = str(voice or "").strip()
    if normalized not in CURATED_PIPER_VOICES:
        choices = ", ".join(sorted(CURATED_PIPER_VOICES))
        raise ValueError(f"unsupported Piper speech voice '{normalized}'; choose one of: {choices}")
    return normalized


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_speech_script(script: str, default_voice: str, max_characters: int = 3000, max_speakers: int = 4) -> list[SpeechSegment]:
    """Parse explicit @piper-voice turns into validated contiguous speech segments.

    This syntax is an BDF Studio interpretation of ACE's @speaker workflow, not a
    claim about proprietary SeedAudio or ElevenLabs parsing internals.
    """
    default_voice = normalize_speech_voice(default_voice)
    raw = str(script or "")
    if not raw.strip():
        raise ValueError("speech generation requires a non-empty script")
    if len(raw) > max_characters:
        raise ValueError(f"speech generation script must be at most {max_characters} characters")

    segments: list[SpeechSegment] = []
    current_voice = default_voice
    position = 0
    for match in _MENTION_PATTERN.finditer(raw):
        voice = match.group(1)
        if voice not in CURATED_PIPER_VOICES:
            raise ValueError(f"unknown speech speaker mention '@{voice}'")
        prefix = _clean_text(raw[position:match.start()])
        if prefix:
            segments.append(SpeechSegment(current_voice, prefix))
        current_voice = voice
        position = match.end()

    tail = _clean_text(raw[position:])
    if tail:
        segments.append(SpeechSegment(current_voice, tail))
    if not segments:
        raise ValueError("speech generation script has no spoken text outside speaker mentions")

    voices: list[str] = []
    for segment in segments:
        if segment.voice not in voices:
            voices.append(segment.voice)
    if len(voices) > max_speakers:
        raise ValueError(f"speech generation supports at most {max_speakers} distinct speakers in one bounded script")
    return segments


MAX_SPEECH_ROWS = 64
MAX_SPEECH_ROW_CHARACTERS = 1200
MAX_SPEECH_PAUSE_MS = 5000.0


def _coerce_finite_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise ValueError(f"{label} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number")
    return number


def validate_speech_rate(value: Any, label: str = "speech speed") -> float:
    rate = _coerce_finite_float(value, label)
    if not (0.5 <= rate <= 2.0):
        raise ValueError(f"{label} must be between 0.5 and 2.0")
    return rate


def validate_speech_pitch(value: Any, label: str = "speech pitch") -> float:
    pitch = _coerce_finite_float(value, label)
    if not (-12.0 <= pitch <= 12.0):
        raise ValueError("speech pitch must be between -12 and +12 semitones")
    return pitch


def validate_speech_pause_ms(value: Any, label: str = "speech row pause") -> float:
    pause = _coerce_finite_float(value, label)
    if not (0.0 <= pause <= MAX_SPEECH_PAUSE_MS):
        raise ValueError(f"speech row pause must be between 0 and {MAX_SPEECH_PAUSE_MS:.0f} ms")
    return pause


@dataclass(frozen=True)
class SpeechStoryboardRow:
    """One editable storyboard row: a speaker turn with its own render conditioning."""

    voice: str
    text: str
    speed: float = 1.0
    pitch: float = 0.0
    pause_after_ms: float = 160.0


def validate_storyboard_rows(rows: list[dict], max_rows: int = MAX_SPEECH_ROWS, allow_empty: bool = False) -> list[SpeechStoryboardRow]:
    """Validate storyboard rows strictly; malformed input never produces partial speech."""
    if not isinstance(rows, list) or (not rows and not allow_empty):
        raise ValueError("speech storyboard requires at least one row")
    if len(rows) > max_rows:
        raise ValueError(f"speech storyboard supports at most {max_rows} rows")
    validated: list[SpeechStoryboardRow] = []
    voices: list[str] = []
    allowed_fields = {"voice", "text", "speed", "pitch", "pause_after_ms"}
    for index, raw in enumerate(rows):
        if not isinstance(raw, dict):
            raise ValueError(f"speech storyboard row {index + 1} is not an object")
        unknown = sorted(set(raw) - allowed_fields)
        if unknown:
            raise ValueError(f"speech storyboard row {index + 1} has unknown fields: " + ", ".join(unknown))
        raw_voice = raw.get("voice")
        if raw_voice is not None and not isinstance(raw_voice, str):
            raise ValueError(f"speech storyboard row {index + 1} voice must be a string")
        voice = normalize_speech_voice(raw_voice or "")
        raw_text = raw.get("text")
        if raw_text is not None and not isinstance(raw_text, str):
            raise ValueError(f"speech storyboard row {index + 1} text must be a string")
        text = _clean_text(raw_text or "")
        if not text:
            raise ValueError(f"speech storyboard row {index + 1} has no spoken text")
        if len(text) > MAX_SPEECH_ROW_CHARACTERS:
            raise ValueError(f"speech storyboard row {index + 1} must be at most {MAX_SPEECH_ROW_CHARACTERS} characters")
        raw_speed = raw.get("speed")
        raw_pitch = raw.get("pitch")
        raw_pause = raw.get("pause_after_ms")
        row = SpeechStoryboardRow(
            voice=voice,
            text=text,
            speed=validate_speech_rate(1.0 if raw_speed is None else raw_speed, f"speech storyboard row {index + 1} speed"),
            pitch=validate_speech_pitch(0.0 if raw_pitch is None else raw_pitch, f"speech storyboard row {index + 1} pitch"),
            pause_after_ms=validate_speech_pause_ms(160.0 if raw_pause is None else raw_pause, f"speech storyboard row {index + 1} pause_after_ms"),
        )
        validated.append(row)
        if voice not in voices:
            voices.append(voice)
    if len(voices) > 4:
        raise ValueError("speech generation supports at most four curated speakers")
    return validated


def _split_segment_text(text: str, max_chars: int = MAX_SPEECH_ROW_CHARACTERS) -> list[str]:
    """Split a long speech turn cleanly without exceeding the per-row character cap."""
    remaining = _clean_text(text)
    if len(remaining) <= max_chars:
        return [remaining] if remaining else []
    chunks: list[str] = []
    sentence_marks = "。！？.!?;；"
    clause_marks = "，,、 \t"
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        split_at = -1
        for index in range(len(window) - 1, max(0, max_chars // 2) - 1, -1):
            if window[index] in sentence_marks:
                split_at = index + 1
                break
        if split_at <= 0:
            for index in range(len(window) - 1, max(0, max_chars // 3) - 1, -1):
                if window[index] in clause_marks:
                    split_at = index + 1
                    break
        if split_at <= 0:
            split_at = max_chars
        part = remaining[:split_at].strip()
        if part:
            chunks.append(part)
        remaining = remaining[split_at:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def storyboard_rows_from_script(script: str, default_voice: str) -> list[dict]:
    """Parse script text into validated storyboard rows so the table can import @mention scripts."""
    segments = parse_speech_script(script, default_voice)
    raw_rows: list[dict] = []
    for segment in segments:
        for chunk in _split_segment_text(segment.text):
            raw_rows.append({"voice": segment.voice, "text": chunk, "speed": 1.0, "pitch": 0.0, "pause_after_ms": 160.0})
    validated = validate_storyboard_rows(raw_rows)
    return [
        {"voice": row.voice, "text": row.text, "speed": row.speed, "pitch": row.pitch, "pause_after_ms": row.pause_after_ms}
        for row in validated
    ]


def synthesize_speech_line_preview(speech_engine, output_path: str | Path, voice: str, text: str, speed: float = 1.0, pitch: float = 0.0) -> dict:
    """Render one strictly validated storyboard row independently to an explicit WAV path."""
    import soundfile as sf

    row = validate_storyboard_rows([{"voice": voice, "text": text, "speed": speed, "pitch": pitch, "pause_after_ms": 0.0}])[0]
    if not str(output_path or "").strip():
        raise ValueError("speech preview output path is required")
    target = Path(output_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bdf-studio-speech-preview-", dir=target.parent) as temporary:
        staged = Path(temporary) / "preview.wav"
        speech_engine.synthesize_storyboard(staged, [row])
        info = sf.info(str(staged))
        if int(info.frames) <= 0 or int(info.samplerate) <= 0:
            raise RuntimeError("speech preview produced empty audio")
        atomic_replace(staged, target)
    return {
        "output_path": str(target),
        "sample_rate": int(info.samplerate),
        "channels": int(info.channels),
        "frames": int(info.frames),
        "duration_seconds": float(info.frames) / float(info.samplerate),
        "bytes": target.stat().st_size,
        "job_created": False,
        "row": {
            "voice": row.voice,
            "text": row.text,
            "speed": row.speed,
            "pitch": row.pitch,
            "pause_after_ms": row.pause_after_ms,
        },
    }
