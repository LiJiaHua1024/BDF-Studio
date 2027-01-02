from __future__ import annotations

import hashlib
import inspect
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import soundfile as sf
from pypinyin import Style, lazy_pinyin
from scipy import signal as scipy_signal

from bdf_studio.core.audio import check_audio_file_budget, read_audio
from bdf_studio.core.desktop_logging import redact_log_text
from bdf_studio.core.expression import _seconds_to_ticks_array, _ticks_to_seconds_array
from bdf_studio.core.gpu_detection import apply_rocm_subprocess_env
from bdf_studio.core.models import Note, Phoneme, Project, Track, effective_note_language
from bdf_studio.core.phonemes import (
    _ENGLISH_WORD_PATTERN,
    PhonemeError,
    _rule_based_english,
    cantonese_jyutping_syllables,
    ensure_note_phonemes,
    fold_latin_lyric_text,
    phonemes_for_text,
    soulx_mandarin_tone3,
)
from bdf_studio.core.pitch import CompiledPitchEnvelope, midi_to_hz, note_expression_cents_array
from bdf_studio.core.platform_utils import (
    atomic_copy_file,
    atomic_replace,
    env_get,
    strip_windows_verbatim_prefix,
    subprocess_no_window_kwargs,
)
from bdf_studio.core.timing import validate_absolute_beat_anchor

from .base import EngineUnavailable
from .downloader import external_dir
from .processes import CancellationToken, run_cancellable
from .soulx_worker import (
    WORKER_BACKEND_ENV,
    SoulXWorkerManager,
    SoulXWorkerProtocolError,
    _generated_wav_is_usable,
    resolve_soulx_precision,
)
from .vram import VRAMManager, vram_manager

logger = logging.getLogger(__name__)
_DEFAULT_RUN_CANCELLABLE = run_cancellable


DEFAULT_SOULX_CLI_TIMEOUT_S = 900.0


def _summarize_subprocess_failure(output: str, label: str, returncode: int) -> str:
    """Return a concise sanitized error summary without leaking raw Python tracebacks or paths."""
    lines = [line.strip() for line in str(output or "").splitlines() if line.strip()]
    summary = ""
    for line in reversed(lines):
        if line.startswith(("File ", "Traceback (most recent call last)", "^", "~")):
            continue
        summary = line
        break
    if not summary:
        return f"{label} failed with exit code {returncode}"
    sanitized = redact_log_text(summary)
    if len(sanitized) > 360:
        sanitized = sanitized[:357] + "..."
    return f"{label} failed (exit code {returncode}): {sanitized}"


def _soulx_subprocess_env(repo: Path) -> dict[str, str]:
    from bdf_studio.core.engine_env import engine_subprocess_env

    env = engine_subprocess_env(extra_paths=(repo,), include_cache_dirs=True)
    return apply_rocm_subprocess_env(env)


def _run_checked(cmd, cancellation, cwd, env, label: str, *, timeout: float = DEFAULT_SOULX_CLI_TIMEOUT_S) -> None:
    try:
        result = run_cancellable(
            cmd,
            cancellation,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise EngineUnavailable(f"{label} timed out after {int(timeout)}s") from exc
    if result.returncode != 0:
        raise EngineUnavailable(_summarize_subprocess_failure(result.stdout or "", label, result.returncode))

HOP_MS = 20.0
# Score metadata gets a small leading pre-roll so pre-vowel consonants can
# begin before the symbolic project start. The production renderer trims exactly
# this duration from the generated wav, preserving project-time alignment.
SCORE_PREROLL_S = 0.1


CACHE_SCHEMA_VERSION = "soulx-preprocess-v1"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _repo_revision(repo: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        revision = result.stdout.strip()
        if result.returncode == 0 and revision:
            return revision
    except (OSError, subprocess.SubprocessError):
        pass
    pipeline = repo / "preprocess" / "pipeline.py"
    if pipeline.exists():
        stat = pipeline.stat()
        return f"pipeline-{stat.st_mtime_ns}-{stat.st_size}"
    return "unknown"


def _cache_root() -> Path:
    configured = env_get("BDF_STUDIO_SOULX_CACHE")
    return Path(configured).expanduser().resolve() if configured else external_dir() / ".cache" / "soulx"


def _preprocess_cache_key(audio: Path, kind: str, language: str, repo: Path, device: str) -> str:
    payload = {
        "schema": CACHE_SCHEMA_VERSION,
        "kind": kind,
        "language": language,
        "device": device,
        "audio_sha256": _sha256_file(audio),
        "repo_revision": _repo_revision(repo),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _cached_artifact(audio: Path, kind: str, language: str, repo: Path, device: str, suffix: str) -> Path:
    key = _preprocess_cache_key(audio, kind, language, repo, device)
    return _cache_root() / kind / f"{key}{suffix}"


def _atomic_copy(source: Path, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f"{destination.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        shutil.copyfile(source, temporary)
        atomic_replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination



def _valid_reference_metadata_cache(path: Path) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(data, list) and bool(data) and all(
        isinstance(item, dict) and item.get("duration") and item.get("phoneme")
        for item in data
    )


def _valid_f0_cache(path: Path) -> bool:
    try:
        values = np.load(path, allow_pickle=False)
    except (OSError, ValueError, EOFError):
        return False
    return isinstance(values, np.ndarray) and values.size > 0 and bool(np.isfinite(values).all())


def _cache_hit(path: Path, validator) -> bool:
    try:
        return path.exists() and validator(path)
    except (OSError, ValueError, EOFError):
        return False


def _best_effort_atomic_copy(source: Path, destination: Path) -> Path:
    try:
        return _atomic_copy(source, destination)
    except OSError:
        return source


def _clean_path(path: Path | str) -> Path:
    return Path(strip_windows_verbatim_prefix(str(Path(path).expanduser().resolve())))


def _clean_python_executable() -> str:
    from bdf_studio.core.engine_env import engine_python_executable

    return engine_python_executable()


def soulx_repo_path() -> Path:
    return _clean_path(env_get("BDF_STUDIO_SOULX_REPO", external_dir() / "SoulX-Singer"))


def _phoneset_path(repo: Path) -> Path:
    external_path = repo / "soulxsinger/utils/phoneme/phone_set.json"
    if external_path.exists():
        return external_path
    bundled = Path(__file__).resolve().parent.parent / "resources" / "soulx_phone_set.json"
    if bundled.exists():
        return bundled
    raise EngineUnavailable(f"SoulX-Singer phone set missing: {external_path}; run scripts/bootstrap_models.py")


def _load_phoneset(repo: Path) -> set[str]:
    return set(json.loads(_phoneset_path(repo).read_text(encoding="utf-8")))


_NASAL_MANDARIN_FALLBACKS = {
    "n": "en",
    "ng": "en",
    "hng": "en",
    "m": "en",
    "hm": "en",
    "yo": "o",
}


def _mandarin_syllables(text: str, phoneset: set[str]) -> list[str]:
    syllables: list[str] = []
    for char in text:
        if char.isspace() or char in "，。！？、,.!?":
            continue
        values = lazy_pinyin(char, style=Style.TONE3, errors=lambda x: [])
        if not values or not values[0]:
            raise PhonemeError(f"no Mandarin pronunciation found for '{char}'")
        syllable = soulx_mandarin_tone3(values[0])
        if not syllable:
            raise PhonemeError(f"invalid Mandarin pronunciation '{values[0]}' for '{char}'")
        token = "zh_" + syllable
        if token not in phoneset:
            tone = syllable[-1] if syllable[-1:].isdigit() else "5"
            stem = syllable[:-1] if syllable[-1:].isdigit() else syllable
            fallback_stem = _NASAL_MANDARIN_FALLBACKS.get(stem)
            if fallback_stem:
                for candidate in (f"zh_{fallback_stem}{tone}", f"zh_{fallback_stem}5", f"zh_{fallback_stem}2", f"zh_{fallback_stem}4"):
                    if candidate in phoneset:
                        token = candidate
                        break
        if token not in phoneset:
            raise PhonemeError(f"phoneme '{token}' for '{char}' is not in SoulX-Singer phoneset")
        syllables.append(token)
    if not syllables:
        raise PhonemeError(f"no Mandarin syllables in '{text}'")
    return syllables


def _english_words(text: str, phoneset: set[str]) -> list[str]:
    try:
        import cmudict  # type: ignore

        lexicon = cmudict.dict()
    except Exception:
        lexicon = {}
    folded = fold_latin_lyric_text(text)
    remainder = re.sub(rf"{_ENGLISH_WORD_PATTERN}|[\s，。！？、,.!?]+", "", folded)
    if remainder:
        raise PhonemeError(f"English lyrics contain unsupported character '{remainder[0]}'")
    normalized = folded.lower()
    words: list[str] = []
    for raw_word in re.findall(_ENGLISH_WORD_PATTERN, normalized):
        word = raw_word.strip("'")
        if not word:
            continue
        if word in lexicon:
            phones = []
            for phone in lexicon[word][0]:
                if not re.search(r"\d$", phone) and phone in {"AA", "AE", "AH", "AO", "AW", "AY", "EH", "ER", "EY", "IH", "IY", "OW", "OY", "UH", "UW"}:
                    phone = phone + "0"
                token = "en_" + phone
                if token not in phoneset:
                    raise PhonemeError(f"English phone '{token}' is not in SoulX-Singer phoneset")
                phones.append(token[3:])
            words.append("en_" + "-".join(phones))
        else:
            ipa_symbols = _rule_based_english(word)
            words.extend(_english_override_tokens(ipa_symbols, phoneset))
    if not words:
        raise PhonemeError(f"no English words in '{text}'")
    return words


def _mixed_mandarin_english_tokens(text: str, phoneset: set[str]) -> list[str]:
    """Build mixed zh_/en_ tokens from explicit script segments.

    SoulX's data processor expands each token by prefix independently; it does not
    require the whole note stream to use one phone family. Cantonese is not guessed
    from Han text because its orthography is ambiguous with Mandarin.
    """
    normalized = fold_latin_lyric_text(text)
    pieces = re.findall(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}", normalized)
    if not pieces:
        if re.search(r"[\u3040-\u30ff]", normalized):
            raise PhonemeError("Japanese script is not supported in mixed Mandarin/English mode; choose a supported explicit language instead of silent substitution")
        raise PhonemeError(f"no Mandarin or English lyric units found in '{text}'")
    remainder = re.sub(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}|[\s，。！？、,.!?]+", "", normalized)
    if remainder:
        raise PhonemeError(f"mixed Mandarin/English lyrics contain unsupported character '{remainder[0]}'")
    tokens: list[str] = []
    for piece in pieces:
        if "\u3400" <= piece[0] <= "\u9fff" or "\uf900" <= piece[0] <= "\ufaff":
            tokens.extend(_mandarin_syllables(piece, phoneset))
        else:
            tokens.extend(_english_words(piece, phoneset))
    if not tokens:
        raise PhonemeError(f"no mixed-language SoulX tokens in '{text}'")
    return tokens


def _mixed_cantonese_english_tokens(text: str, phoneset: set[str]) -> list[str]:
    """Build explicit mixed yue_/en_ tokens without guessing Cantonese."""
    normalized = fold_latin_lyric_text(text)
    pieces = re.findall(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}", normalized)
    if not pieces:
        raise PhonemeError(f"no Cantonese or English lyric units found in '{text}'")
    remainder = re.sub(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}|[\s，。！？、,.!?]+", "", normalized)
    if remainder:
        raise PhonemeError(f"mixed Cantonese/English lyrics contain unsupported character '{remainder[0]}'")
    tokens: list[str] = []
    for piece in pieces:
        if "\u3400" <= piece[0] <= "\u9fff" or "\uf900" <= piece[0] <= "\ufaff":
            tokens.extend(_cantonese_syllables(piece, phoneset))
        else:
            tokens.extend(_english_words(piece, phoneset))
    return tokens


def _canonical_language(language: str) -> str:
    lowered = str(language or "").strip().lower()
    if lowered in {"en", "en-us", "en-gb", "english"} or lowered.startswith("en-"):
        return "English"
    if lowered in {"yue", "cantonese", "zh-hk"}:
        return "Cantonese"
    if lowered in {"zh", "zh-cn", "mandarin", "cmn", "mixed", "multilingual", "zh-en", "en-zh"}:
        return "Mandarin"
    raise PhonemeError(f"SoulX-Singer language unsupported: {language}")


def _metadata_language_for_track(track: Track) -> str:
    """Choose truthful dominant prompt metadata language for mixed zh/en scores."""
    lowered = track.language.lower()
    import re

    active_notes = track.active_vocal_notes()
    if lowered in {"mixed-yue", "yue-en", "en-yue", "cantonese-english"}:
        cjk_units = sum(len(re.findall(r"[\u3400-\u9fff\uf900-\ufaff]", note.lyric)) for note in active_notes)
        english_units = sum(len(re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)*", note.lyric.replace("\u2019", "'").replace("\u2018", "'"))) for note in active_notes)
        return "English" if english_units > cjk_units else "Cantonese"
    if lowered not in {"mixed", "multilingual", "zh-en", "en-zh"}:
        return _canonical_language(track.language)
    cjk_units = 0
    english_units = 0
    for note in active_notes:
        cjk_units += len(re.findall(r"[\u3400-\u9fff\uf900-\ufaff]", note.lyric))
        english_units += len(re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)*", note.lyric.replace("\u2019", "'").replace("\u2018", "'")))
    return "English" if english_units > cjk_units else "Mandarin"


def _reference_language_for_track(track: Track, reference: Path) -> str:
    """Resolve the reference prompt's own language rather than flipping per target clip.

    Using target-clip language causes wrong-language ASR alignment on cross-lingual prompts
    and timbre discontinuities across Mandarin/English clips in mixed-language tracks.
    """
    raw = f"{getattr(track, 'voice_id', '')} {reference.stem}".lower()
    tokens = [tok for tok in re.split(r"[^a-z0-9]+", raw) if tok]
    token_set = set(tokens)
    bigrams = {f"{a}-{b}" for a, b in zip(tokens, tokens[1:], strict=False)}
    if "cantonese" in token_set or "yue" in token_set or "zh-hk" in bigrams:
        return "Cantonese"
    if "mandarin" in token_set or "zh" in token_set or "cmn" in token_set:
        return "Mandarin"
    if "english" in token_set or "en" in token_set:
        return "English"
    lowered = str(track.language or "").lower()
    if lowered in {"mixed-yue", "yue-en", "en-yue", "cantonese-english"}:
        return "Cantonese"
    if lowered in {"mixed", "multilingual", "zh-en", "en-zh"}:
        return "Mandarin"
    return _canonical_language(track.language)


def _cantonese_syllables(text: str, phoneset: set[str]) -> list[str]:
    syllables = []
    for syllable in cantonese_jyutping_syllables(text):
        token = "yue_" + syllable
        if token not in phoneset:
            raise PhonemeError(f"Cantonese syllable '{token}' is not in SoulX-Singer phoneset")
        syllables.append(token)
    return syllables


def lyric_to_soulx_tokens(text: str, language: str, phoneset: set[str]) -> list[str]:
    language = language.lower()
    if language in {"mixed", "multilingual", "zh-en", "en-zh"}:
        return _mixed_mandarin_english_tokens(text, phoneset)
    if language in {"mixed-yue", "yue-en", "en-yue", "cantonese-english"}:
        return _mixed_cantonese_english_tokens(text, phoneset)
    if language in {"zh", "zh-cn", "mandarin", "cmn"}:
        return _mandarin_syllables(text, phoneset)
    if language in {"en", "en-us", "en-gb", "english"}:
        return _english_words(text, phoneset)
    if language in {"yue", "cantonese", "zh-hk"}:
        return _cantonese_syllables(text, phoneset)
    raise PhonemeError(f"SoulX-Singer score language unsupported by this adapter: {language}")


_EN_IPA_TO_ARPA = {
    "ə": ("AH0",), "ən": ("AH0", "N"), "ʌ": ("AH0",), "ɪ": ("IH0",), "i": ("IY0",), "u": ("UW0",),
    "ʊ": ("UH0",), "ɑ": ("AA0",), "ɒ": ("AA0",), "ɔ": ("AO0",), "ɛ": ("EH0",),
    "æ": ("AE0",), "ɝ": ("ER0",), "ɚ": ("ER0",), "aɪ": ("AY0",), "eɪ": ("EY0",),
    "aʊ": ("AW0",), "oʊ": ("OW0",), "ɔɪ": ("OY0",),
    "θ": ("TH",), "ð": ("DH",), "ʃ": ("SH",), "ʒ": ("ZH",), "tʃ": ("CH",),
    "dʒ": ("JH",), "ŋ": ("NG",), "h": ("HH",), "j": ("Y",), "ɹ": ("R",), "r": ("R",),
    "ks": ("K", "S"),
}


def _english_override_tokens(symbols: list[str], phoneset: set[str]) -> list[str]:
    """Map validated custom English symbols into SoulX's grouped ARPAbet token form."""
    converted: list[str] = []
    for symbol in symbols:
        key = symbol.strip()
        replacements = _EN_IPA_TO_ARPA.get(key, (key.upper(),))
        for replacement in replacements:
            candidates = [replacement]
            if not replacement[-1:].isdigit():
                candidates.append(replacement + "0")
            match = next((candidate for candidate in candidates if "en_" + candidate in phoneset), None)
            if match is None:
                raise PhonemeError(
                    f"manual English phoneme '{symbol}' cannot be represented in the SoulX phoneset; use CMU/ARPAbet or a supported IPA symbol"
                )
            converted.append(match)
    if not converted:
        raise PhonemeError("manual English phoneme override is empty")
    return ["en_" + "-".join(converted)]


def _soulx_tokens_for_note(note: Note, language: str, phoneset: set[str]) -> list[str]:
    """Use custom pronunciation when representable, otherwise canonical lyric tokens.

    Symbol equality—not timing—is the override test because validation materializes
    automatic timed phonemes into saved projects. Upstream Mandarin/Cantonese tokens
    are syllabic, so arbitrary sub-syllable overrides cannot honestly be represented.
    """
    if not note.phonemes:
        return lyric_to_soulx_tokens(note.lyric, language, phoneset)
    try:
        automatic = [token.symbol for token in phonemes_for_text(note.lyric, language)]
    except PhonemeError:
        automatic = []
    current = [phoneme.symbol for phoneme in note.phonemes]
    if current == automatic:
        return lyric_to_soulx_tokens(note.lyric, language, phoneset)

    lowered = language.lower()
    if lowered in {"en", "en-us", "en-gb", "english"}:
        return _english_override_tokens(current, phoneset)
    if lowered in {"mixed", "multilingual", "zh-en", "en-zh"} and current and all(
        symbol in phoneset and symbol.startswith(("zh_", "en_")) for symbol in current
    ):
        return current
    if lowered in {"mixed-yue", "yue-en", "en-yue", "cantonese-english"} and current and all(
        symbol in phoneset and symbol.startswith(("yue_", "en_")) for symbol in current
    ):
        return current
    prefix = "yue_" if lowered in {"yue", "cantonese", "zh-hk"} else "zh_"
    if current and all(symbol in phoneset and symbol.startswith(prefix) for symbol in current):
        return current
    family = "Cantonese" if prefix == "yue_" else "Mandarin"
    raise PhonemeError(
        f"manual {family} sub-syllable phoneme overrides cannot be represented by SoulX's syllable-level tokens; "
        f"use exact upstream {prefix}* syllable tokens or reset the override"
    )


def _upstream_token_preonset_ms(tokens: list[str], language: str) -> float:
    """Infer whether the first upstream syllable token has a pre-vowel onset consonant."""
    if not tokens:
        return 0.0
    first = tokens[0]
    if first.startswith("zh_"):
        syllable = first[3:].rstrip("123456789")
        if syllable.startswith(("zh", "ch", "sh")):
            return 45.0
        return 45.0 if syllable[:1] in set("bpmfdtnlgkhjqxrzcs") else 0.0
    if first.startswith("yue_"):
        syllable = first[4:].rstrip("123456789")
        if syllable in {"m", "ng"}:
            return 0.0
        if syllable.startswith(("gw", "kw", "ng")):
            return 45.0
        return 45.0 if syllable[:1] in set("bpmfdtnlgkhwzcsj") else 0.0
    return 0.0


def _envelope_cents(points, tick: float) -> float:
    if not points:
        return 0.0
    ordered = sorted(points, key=lambda p: p.ticks)
    if tick <= ordered[0].ticks:
        return float(ordered[0].value)
    if tick >= ordered[-1].ticks:
        return float(ordered[-1].value)
    for left, right in zip(ordered, ordered[1:], strict=False):
        if left.ticks <= tick <= right.ticks:
            span = max(1e-9, right.ticks - left.ticks)
            ratio = (tick - left.ticks) / span
            return float(left.value + (right.value - left.value) * ratio)
    return 0.0


def _f0_for_notes(project: Project, notes: Sequence[Note], end_ms: int, pitch_automation=None, leading_ms: float = 0.0) -> list[float]:
    frames = max(1, int(round(end_ms / HOP_MS)) + 1)
    if not notes:
        return [0.0] * frames
    f0 = np.zeros(frames, dtype=np.float64)
    boundary_ticks = np.empty(len(notes) * 2, dtype=np.float64)
    for idx, note in enumerate(notes):
        boundary_ticks[2 * idx] = note.start_ticks
        boundary_ticks[2 * idx + 1] = note.end_ticks
    boundary_ms = _ticks_to_seconds_array(project, boundary_ticks) * 1000.0 + leading_ms

    compiled_auto = CompiledPitchEnvelope(pitch_automation) if pitch_automation is not None else None
    if compiled_auto is not None and not compiled_auto.empty:
        project_s = np.maximum(0.0, np.arange(frames, dtype=np.float64) * HOP_MS - leading_ms) / 1000.0
        frame_ticks = _seconds_to_ticks_array(project, project_s)
    else:
        frame_ticks = None

    for idx, note in enumerate(notes):
        note_start_ms = float(boundary_ms[2 * idx])
        note_end_ms = float(boundary_ms[2 * idx + 1])
        note_duration_ms = max(1e-9, note_end_ms - note_start_ms)
        start = max(0, int(round(note_start_ms / HOP_MS)))
        end = min(frames, max(start + 1, int(round(note_end_ms / HOP_MS))))
        if end <= start:
            continue
        offsets_ms = np.arange(start, end, dtype=np.float64) * HOP_MS - note_start_ms
        cents = note_expression_cents_array(note, offsets_ms, note_duration_ms)
        base = midi_to_hz(note.pitch)
        if compiled_auto is not None and not compiled_auto.empty:
            auto_cents, voiced = compiled_auto.evaluate_array(frame_ticks[start:end], note.pitch)
            total_cents = cents + auto_cents
            if np.all(voiced):
                f0[start:end] = base * (2.0 ** (total_cents / 1200.0))
            elif np.any(voiced):
                sub = f0[start:end]
                sub[voiced] = base * (2.0 ** (total_cents[voiced] / 1200.0))
        else:
            f0[start:end] = base * (2.0 ** (cents / 1200.0))
    return np.round(f0, 1).tolist()



def continuation_seed_pair(continuation_seed: dict, track_language: str, phoneset: set[str]) -> tuple[str, str]:
    """Translate a portable lyric seed into the exact upstream continuation token pair."""
    seed_language = str(continuation_seed.get("language") or track_language)
    seed_note = Note(
        start_ticks=0,
        duration_ticks=1,
        pitch=60,
        lyric=str(continuation_seed.get("lyric") or ""),
        language=seed_language,
        phonemes=[Phoneme(symbol=str(symbol)) for symbol in continuation_seed.get("phoneme_symbols") or []],
    )
    seed_tokens = _soulx_tokens_for_note(seed_note, seed_language, phoneset)
    return seed_tokens[-1], seed_note.lyric


_SOULX_REST_LYRICS = frozenset({"", "_", "sp", "ap", "sil", "pau", "br"})


def _is_soulx_rest_note(note: Note) -> bool:
    return note.lyric.strip().lower() in _SOULX_REST_LYRICS and not note.phonemes


def build_soulx_target_metadata(project: Project, track: Track, phoneset_path: Path, preroll_s: float = SCORE_PREROLL_S, continuation_seed: tuple[str, str] | None = None) -> list[dict]:
    raw_notes = track.active_vocal_notes()
    if not raw_notes:
        raise ValueError("cannot render an empty vocal track")
    notes = [note for note in raw_notes if not _is_soulx_rest_note(note)]
    if not notes:
        raise ValueError("cannot render a vocal track with no singable lyrics")
    for note in notes:
        if note.lyric.strip() not in {"-", "+"}:
            ensure_note_phonemes(note, effective_note_language(note, track), project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0)
    validate_absolute_beat_anchor(notes, project.ppq, project.bpm, project=project)
    phoneset = set(json.loads(phoneset_path.read_text(encoding="utf-8")))

    durations: list[float] = []
    text: list[str] = []
    phonemes: list[str] = []
    pitches: list[int] = []
    types: list[int] = []
    entry_note_ids: list[str | None] = []
    cursor_s = 0.0

    def append_item(
        duration_s: float,
        text_value: str,
        phoneme_value: str,
        pitch: int,
        note_type: int,
        owner_note_id: str | None = None,
    ) -> None:
        if duration_s <= 0.0005:
            return
        durations.append(float(duration_s))
        text.append(text_value)
        phonemes.append(phoneme_value)
        pitches.append(pitch)
        types.append(note_type)
        entry_note_ids.append(owner_note_id)

    def spacer(duration_s: float) -> None:
        append_item(duration_s, "<SP>", "<SP>", 0, 1, None)

    def steal_time_before_onset(amount_s: float, note: Note) -> float:
        """Make room for a pre-vowel onset from trailing silence or the immediate predecessor note.

        Returns the actual amount stolen (<= amount_s). Never touches any spacer
        preceding the predecessor note (preventing early-shift of short predecessors,
        GAP-ENG-B-01), and distributes borrowing proportionally across all tokens of
        a multi-token predecessor note while respecting safe per-token sustain floors
        (GAP-ENG-B-02).
        """
        requested = max(0.0, float(amount_s))
        remaining = requested

        # 1) Consume only trailing spacers directly preceding the current note.
        while remaining > 1e-9 and durations and types[-1] == 1:
            take = min(durations[-1], remaining)
            durations[-1] -= take
            remaining -= take
            if durations[-1] <= 0.0005:
                remaining = max(0.0, remaining - durations[-1])
                for values in (durations, text, phonemes, pitches, types, entry_note_ids):
                    values.pop()

        if remaining <= 1e-9 or not durations:
            return requested - remaining

        # 2) Identify all contiguous trailing tokens belonging to the single immediate predecessor note.
        pred_note_id = entry_note_ids[-1]
        if pred_note_id is None:
            return requested - remaining
        pred_indices: list[int] = []
        idx = len(durations) - 1
        while idx >= 0 and types[idx] != 1 and entry_note_ids[idx] == pred_note_id:
            pred_indices.append(idx)
            idx -= 1
        pred_indices.reverse()

        # Preserve a safe floor per token (at least 20ms and at least 50% of token duration)
        # so short notes are never silently crushed to 20ms or shifted early.
        reducible = [max(0.0, durations[i] - max(0.02, durations[i] * 0.5)) for i in pred_indices]
        total_reducible = sum(reducible)
        if total_reducible <= 1e-9:
            return requested - remaining

        donate = min(remaining, total_reducible)
        last_idx = pred_indices[-1]
        if reducible[-1] >= donate:
            durations[last_idx] -= donate
        else:
            # Distribute proportionally across all tokens of the predecessor note.
            for token_idx, token_red in zip(pred_indices, reducible, strict=False):
                if token_red <= 0.0:
                    continue
                share = donate * (token_red / total_reducible)
                durations[token_idx] -= min(token_red, share)
        remaining = max(0.0, remaining - donate)
        return requested - remaining

    continuation_token = continuation_seed[0] if continuation_seed is not None else None
    continuation_lyric = continuation_seed[1] if continuation_seed is not None else None
    for note in notes:
        project_start_s = project.ticks_to_seconds(note.start_ticks)
        duration_s = project.tick_duration_seconds(note.start_ticks, note.duration_ticks)
        project_end_s = project_start_s + duration_s
        is_continuation = note.lyric.strip() in {"-", "+"}
        if is_continuation:
            if continuation_token is None or continuation_lyric is None:
                raise PhonemeError("melisma continuation '-' cannot appear before a sung lyric note")
            tokens = [continuation_token]
            text_value = continuation_lyric
            note_type = 3
            preonset_s = 0.0
        else:
            tokens = _soulx_tokens_for_note(note, effective_note_language(note, track), phoneset)
            text_value = note.lyric
            note_type = 2
            continuation_token = tokens[-1]
            continuation_lyric = note.lyric
            negative_onsets = [p.start_ms for p in note.phonemes if not p.is_vowel and p.start_ms < 0]
            internal_preonset_ms = abs(min(negative_onsets)) if negative_onsets else 0.0
            preonset_s = max(internal_preonset_ms, _upstream_token_preonset_ms(tokens, effective_note_language(note, track))) / 1000.0

        # Symbolic note onset is the first-vowel anchor. SoulX's public score format
        # only exposes syllable/word token durations, so the token onset is shifted
        # earlier by the validated 40-90ms pre-vowel consonant span. A leading
        # pre-roll makes that representable even at project time zero; the renderer
        # trims the pre-roll after synthesis. This is an upstream-format approximation
        # of sub-syllable timing, not a claim that SoulX exposes exact phoneme boundaries.
        desired_start_s = project_start_s - preonset_s + preroll_s
        end_s = project_end_s + preroll_s
        if desired_start_s > cursor_s:
            spacer(desired_start_s - cursor_s)
            cursor_s = desired_start_s
        elif desired_start_s < cursor_s:
            stolen = steal_time_before_onset(cursor_s - desired_start_s, note)
            cursor_s = cursor_s - stolen

        total_s = end_s - cursor_s
        if total_s <= 0.02:
            raise PhonemeError(f"note {note.id} is too short to render truthfully")
        each = total_s / len(tokens)
        for token in tokens:
            append_item(each, text_value, token, note.pitch, note_type, note.id)
        cursor_s = end_s

    project_end_timeline_s = max(
        cursor_s + 0.25,
        project.ticks_to_seconds(project.duration_ticks()) + preroll_s + 0.05,
    )
    spacer(project_end_timeline_s - cursor_s)
    end_ms = int(round(project_end_timeline_s * 1000.0))
    f0 = _f0_for_notes(project, notes, end_ms, track.active_vocal_lane("pitch_cents", copy_points=False), leading_ms=preroll_s * 1000.0)
    return [
        {
            "index": f"bdf_studio_{track.id}",
            "language": _metadata_language_for_track(track),
            "time": [0, end_ms],
            "duration": " ".join(f"{x:.3f}".rstrip("0").rstrip(".") for x in durations),
            "text": " ".join(text),
            "phoneme": " ".join(phonemes),
            "note_pitch": " ".join(str(x) for x in pitches),
            "note_type": " ".join(str(x) for x in types),
            "f0": " ".join(str(x) for x in f0),
        }
    ]


def _trim_score_preroll(generated: Path, output_path: Path, preroll_s: float = SCORE_PREROLL_S, keep_preroll_s: float = 0.0) -> None:
    import soundfile as sf

    preroll_val = float(preroll_s)
    keep_val = float(keep_preroll_s)
    if not math.isfinite(preroll_val) or preroll_val < 0.0:
        raise ValueError(f"preroll_s must be finite and non-negative, got {preroll_s!r}")
    if not math.isfinite(keep_val) or keep_val < 0.0:
        raise ValueError(f"keep_preroll_s must be finite and non-negative, got {keep_preroll_s!r}")
    audio, sample_rate = sf.read(str(generated), always_2d=True)
    kept = max(0.0, min(preroll_val, keep_val))
    trim_samples = int(round(max(0.0, preroll_val - kept) * sample_rate))
    if audio.shape[0] <= trim_samples:
        raise EngineUnavailable("SoulX-Singer output is shorter than the score pre-roll")
    trimmed = audio[trim_samples:]
    if trim_samples > 0 and len(trimmed) > 1:
        fade = min(len(trimmed), max(1, int(round(0.004 * sample_rate))))
        if fade > 1:
            trimmed = trimmed.copy()
            trimmed[:fade] *= np.linspace(0.0, 1.0, fade, dtype=trimmed.dtype)[:, None]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output_path.with_name(f".{output_path.stem}.{uuid.uuid4().hex}.tmp{output_path.suffix or '.wav'}")
    try:
        sf.write(str(temp_path), trimmed, sample_rate)
        atomic_replace(temp_path, output_path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def resolve_soulx_control_mode(track: Track) -> Literal["score", "melody"]:
    """Select SoulX score vs dense-F0 melody control.

    Plain MIDI scores render with upstream ``--control score`` so SoulX-Singer's
    flow-matching decoder synthesizes natural human scoops, unvoiced consonants,
    and vibrato instead of locking to a robotic square-wave F0 staircase. When
    a track or clip contains explicit user pitch-curve, voiceless, or vibrato
    edits, ``auto`` switches automatically to ``--control melody``.
    """
    mode = getattr(track, "vocal_control_mode", "auto") or "auto"
    if mode == "score":
        return "score"
    if mode == "melody":
        return "melody"
    pitch_points = track.active_vocal_lane("pitch_cents", copy_points=False)
    if any(
        abs(float(point.value)) > 1e-6
        or point.voiced is False
        or point.absolute_pitch is not None
        for point in pitch_points
    ):
        return "melody"
    for note in track.active_vocal_notes():
        if note.pitch_curve or note.vibrato is not None:
            return "melody"
    return "score"


def prepare_normalized_reference(
    reference: Path,
    *,
    target_rms_db: float = -18.0,
    low_rms_threshold_db: float = -21.0,
    cache_root: Path | None = None,
) -> Path:
    """Return a non-destructively normalized cached WAV when a reference is too quiet or clipping."""
    src = _clean_path(reference)
    try:
        check_audio_file_budget(src)
        data, sr = sf.read(str(src), dtype="float32", always_2d=False)
    except Exception:
        try:
            data, sr = read_audio(src)
        except Exception:
            return src

    arr = np.asarray(data, dtype=np.float32)
    if arr.size == 0 or not np.all(np.isfinite(arr)) or int(sr) <= 0:
        return src
    mono = np.mean(arr, axis=1) if arr.ndim > 1 else arr
    pre_rms = float(np.sqrt(np.mean(np.square(mono), dtype=np.float64)))
    if pre_rms <= 1e-8:
        return src
    pre_rms_db = 20.0 * float(np.log10(pre_rms))
    if pre_rms_db <= -65.0:
        return src

    pre_peak = float(np.max(np.abs(arr)))
    needs_normalize = pre_rms_db < float(low_rms_threshold_db) or pre_peak > 0.99 or pre_rms_db > -12.0
    needs_wav_transcode = src.suffix.lower() != ".wav"
    if not needs_normalize and not needs_wav_transcode:
        return src

    tag = "norm-v1" if needs_normalize else "wav-v1"
    key_payload = f"{_sha256_file(src)}:{tag}:{float(target_rms_db):.2f}:{float(low_rms_threshold_db):.2f}"
    digest = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()
    root = Path(cache_root) if cache_root is not None else _cache_root()
    cached = _clean_path(root / "normalized-reference" / f"{digest}.wav")
    try:
        if cached.exists() and cached.stat().st_size > 44:
            return cached
    except OSError:
        pass

    if not needs_normalize:
        normalized = np.clip(arr, -0.99, 0.99).astype(np.float32)
    else:
        filtered = arr
        if filtered.shape[0] > 24 and int(sr) >= 200:
            cutoff_norm = min(0.95, 60.0 / (float(sr) / 2.0))
            if cutoff_norm > 0.0:
                sos = scipy_signal.butter(2, cutoff_norm, btype="highpass", output="sos")
                filtered = scipy_signal.sosfiltfilt(sos, filtered, axis=0).astype(np.float32)

        mono_post = np.mean(filtered, axis=1) if filtered.ndim > 1 else filtered
        post_rms = float(np.sqrt(np.mean(np.square(mono_post), dtype=np.float64)))
        if not np.isfinite(post_rms) or post_rms <= 1e-8:
            return src
        post_peak = float(np.max(np.abs(filtered)))
        target_rms = 10.0 ** (float(target_rms_db) / 20.0)
        gain = target_rms / post_rms
        if post_peak > 0.0:
            gain = min(gain, 0.891 / post_peak)
        normalized = np.clip(filtered * np.float32(gain), -0.891, 0.891).astype(np.float32)

    temporary = cached.with_name(f".{cached.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        cached.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(temporary), normalized, int(sr), format="WAV", subtype="PCM_24")
        atomic_replace(temporary, cached)
        return cached
    except (OSError, RuntimeError, sf.LibsndfileError) as exc:
        logger.warning("Failed writing normalized reference cache %s (%s); using original reference", cached, exc)
        return src
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


class SoulXSingerEngine:
    def __init__(
        self,
        repo_path: Path | None = None,
        device: str = "cuda",
        vram: VRAMManager | None = None,
        *,
        warm_worker: bool | None = None,
        idle_timeout_s: float | None = None,
    ):
        self._explicit_repo = repo_path is not None
        self.repo = _clean_path(repo_path or soulx_repo_path())
        self.device = device
        self.vram = vram or vram_manager
        self._vram_owner_id = f"soulx:{uuid.uuid4().hex}"
        self._warm_worker_override = warm_worker
        self.last_stage_timings_ms: dict[str, float] = {}
        self._worker = SoulXWorkerManager(self.repo, device=self.device, idle_timeout_s=idle_timeout_s)
        if hasattr(self.vram, "register_eviction_hook"):
            worker = self._worker

            def _evict_svs(w=worker) -> None:
                if w.current_mode in {"svs", None}:
                    w.unload()

            def _evict_svc(w=worker) -> None:
                if w.current_mode in {"svc", None}:
                    w.unload()

            if self._vram_method_accepts(self.vram.register_eviction_hook, "owner_id"):
                self.vram.register_eviction_hook("soulx-singer", _evict_svs, owner_id=self._vram_owner_id, owner=self)
                self.vram.register_eviction_hook("soulx-singer-svc", _evict_svc, owner_id=self._vram_owner_id, owner=self)
            else:
                self.vram.register_eviction_hook("soulx-singer", _evict_svs)
                self.vram.register_eviction_hook("soulx-singer-svc", _evict_svc)

    @staticmethod
    def _vram_method_accepts(method: Any, param_name: str) -> bool:
        try:
            sig = inspect.signature(method)
        except (TypeError, ValueError):
            return False
        return param_name in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )

    def _warm_resident_gb(self, mode: str) -> float:
        """Return already-reserved SoulX VRAM when the warm worker already holds this model."""
        if not self._should_use_warm_worker():
            return 0.0
        if self._worker.is_alive() and self._worker.current_mode == mode:
            return 5.5
        return 0.0

    def _acquire_vram(
        self,
        family: str,
        estimated_gb: float,
        warm_mode: str,
        *,
        cancellation: CancellationToken | None = None,
    ):
        resident_gb = self._warm_resident_gb(warm_mode)
        kwargs: dict[str, Any] = {"estimated_gb": estimated_gb}
        try:
            sig = inspect.signature(self.vram.acquire)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if resident_gb > 0.0 and ("already_resident_gb" in sig.parameters or has_var_kw):
                kwargs["already_resident_gb"] = resident_gb
            if cancellation is not None and ("cancel_check" in sig.parameters or has_var_kw):
                kwargs["cancel_check"] = lambda: cancellation.cancelled
            if "owner_id" in sig.parameters or has_var_kw:
                kwargs["owner_id"] = self._vram_owner_id
        except (TypeError, ValueError):
            pass
        return self.vram.acquire(family, **kwargs)

    def _evict_if_mode(self, mode: str) -> None:
        if self._worker.current_mode in {mode, None}:
            self._worker.unload()

    def refresh_repo_from_env(self) -> None:
        self._worker.unload()
        if not self._explicit_repo:
            new_repo = _clean_path(soulx_repo_path())
            self.repo = new_repo
            self._worker.repo = new_repo

    def _should_use_warm_worker(self) -> bool:
        raw_env = env_get("BDF_STUDIO_SOULX_WARM_WORKER", "").strip().lower()
        if raw_env in {"0", "false", "off", "no"}:
            return False
        if self._warm_worker_override is not None:
            return bool(self._warm_worker_override)
        if (env_get(WORKER_BACKEND_ENV, "") or "").strip():
            return True
        return run_cancellable is _DEFAULT_RUN_CANCELLABLE

    def worker_status(self) -> dict[str, Any]:
        return {**self._worker.status(), "enabled": self._should_use_warm_worker()}

    def unload_worker(self) -> bool:
        return self._worker.unload()

    def shutdown(self) -> None:
        self._worker.unload()
        if hasattr(self.vram, "unregister_eviction_hook"):
            if self._vram_method_accepts(self.vram.unregister_eviction_hook, "owner_id"):
                self.vram.unregister_eviction_hook("soulx-singer", owner_id=self._vram_owner_id)
                self.vram.unregister_eviction_hook("soulx-singer-svc", owner_id=self._vram_owner_id)
            else:
                self.vram.unregister_eviction_hook("soulx-singer")
                self.vram.unregister_eviction_hook("soulx-singer-svc")

    def availability_error(self) -> str | None:
        try:
            self._require()
            self._model_path(svc=False)
        except EngineUnavailable as exc:
            return str(exc)
        return None

    def _require(self) -> None:
        if not (self.repo / "cli/inference.py").exists():
            raise EngineUnavailable(
                f"SoulX-Singer source is missing at {self.repo}; run scripts/bootstrap_models.py"
            )

    def _model_path(self, svc: bool = False) -> Path:
        name = "model-svc.pt" if svc else "model.pt"
        path = self.repo / "pretrained_models/SoulX-Singer" / name
        if not path.exists():
            raise EngineUnavailable(
                f"Missing SoulX-Singer checkpoint {path}. Download public weights with scripts/bootstrap_models.py"
            )
        return path

    def preprocess_reference(self, reference_voice: Path, work_dir: Path, language: str = "Mandarin", cancellation: CancellationToken | None = None, progress=None) -> Path:
        reference_voice = _clean_path(reference_voice)
        work_dir = _clean_path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        canonical_language = _canonical_language(language)
        cache_path = _cached_artifact(reference_voice, "reference-metadata", canonical_language, self.repo, self.device, ".json")
        if _cache_hit(cache_path, _valid_reference_metadata_cache):
            if progress:
                progress(0.22, "reference voice cache hit")
            return cache_path
        # Upstream preprocessing blindly writes a metadata sidecar beside its input
        # audio. Never hand it the user's/library reference path directly: copy the
        # small prompt into the disposable work dir so bundled resources and source
        # folders are not polluted with generated cache files.
        local_reference = work_dir / f"reference_input{reference_voice.suffix or '.wav'}"
        shutil.copy2(reference_voice, local_reference)
        cmd = [
            _clean_python_executable(),
            "-m",
            "preprocess.pipeline",
            "--audio_path",
            str(_clean_path(local_reference)),
            "--save_dir",
            str(_clean_path(work_dir)),
            "--language",
            canonical_language,
            "--device",
            self.device,
            "--vocal_sep",
            "False",
            "--max_merge_duration",
            "30000",
            "--midi_transcribe",
            "True",
        ]
        env = _soulx_subprocess_env(self.repo)
        if progress:
            progress(0.12, "preprocessing reference voice")
        _run_checked(cmd, cancellation, self.repo, env, "SoulX reference preprocessing")
        if progress:
            progress(0.22, "reference voice prepared")
        metadata_path = work_dir / "metadata.json"
        if not metadata_path.exists():
            raise EngineUnavailable(f"preprocess did not produce expected metadata: {metadata_path}")
        return _best_effort_atomic_copy(metadata_path, cache_path)

    def render_score(self, project: Project, track: Track, output_path: Path, reference_voice: Path | None = None, cancellation: CancellationToken | None = None, progress=None, continuation_seed: dict | None = None, keep_preroll_s: float = 0.0) -> Path:
        keep_preroll_val = float(keep_preroll_s)
        if not math.isfinite(keep_preroll_val) or keep_preroll_val < 0.0:
            raise ValueError(f"keep_preroll_s must be finite and non-negative, got {keep_preroll_s!r}")
        self._require()
        model = self._model_path(svc=False)
        raw_ref = reference_voice or (Path(track.reference_voice_path) if track.reference_voice_path else None)
        reference = _clean_path(raw_ref) if raw_ref is not None else None
        if reference is None or not reference.exists():
            raise EngineUnavailable("zero-shot SVS requires a reference voice audio file")
        phoneset_path = _phoneset_path(self.repo)
        phoneset = set(json.loads(phoneset_path.read_text(encoding="utf-8")))
        seed_pair = continuation_seed_pair(continuation_seed, track.language, phoneset) if continuation_seed else None
        metadata = build_soulx_target_metadata(project, track, phoneset_path, continuation_seed=seed_pair)
        output_path = _clean_path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        effective_reference = _clean_path(prepare_normalized_reference(reference))
        pitch_shift = int(getattr(track, "vocal_pitch_shift", 0) or 0)
        auto_shift = bool(getattr(track, "vocal_auto_shift", False)) and pitch_shift == 0
        with tempfile.TemporaryDirectory(prefix="bdf-studio-soulx-") as tmp:
            tmpdir = _clean_path(tmp)
            target_path = tmpdir / "target.json"
            target_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            if progress:
                progress(0.08, "waiting for SoulX-Singer VRAM slot")
            with self._acquire_vram("soulx-singer", 5.5, "svs", cancellation=cancellation):
                ref_lang = _reference_language_for_track(track, reference)
                prompt_meta = _clean_path(self.preprocess_reference(effective_reference, tmpdir / "prompt", ref_lang, cancellation, progress))
                if progress:
                    progress(0.28, "preparing SoulX-Singer inference")
                save_dir = tmpdir / "generated"
                env = _soulx_subprocess_env(self.repo)
                control_mode = resolve_soulx_control_mode(track)
                precision_label, use_fp16 = resolve_soulx_precision(self.device)
                # Keep upstream's FP32 default unless policy enables FP16 on CUDA: FP16
                # measurably degrades dense-F0 melody adherence on Turing-class GPUs.
                cmd = [
                    _clean_python_executable(),
                    "-m",
                    "cli.inference",
                    "--device",
                    self.device,
                    "--model_path",
                    str(model),
                    "--config",
                    "soulxsinger/config/soulxsinger.yaml",
                    "--prompt_wav_path",
                    str(effective_reference),
                    "--prompt_metadata_path",
                    str(prompt_meta),
                    "--target_metadata_path",
                    str(target_path),
                    "--phoneset_path",
                    "soulxsinger/utils/phoneme/phone_set.json",
                    "--save_dir",
                    str(save_dir),
                    "--pitch_shift",
                    str(pitch_shift),
                    "--control",
                    control_mode,
                ]
                if auto_shift:
                    cmd.append("--auto_shift")
                if use_fp16:
                    cmd.append("--fp16")
                if progress:
                    progress(0.34, "running SoulX-Singer inference")
                used_warm = False
                if self._should_use_warm_worker():
                    try:
                        reply = self._worker.request(
                            {
                                "op": "render_score",
                                "repo": str(self.repo),
                                "device": self.device,
                                "precision": precision_label,
                                "model_path": str(model),
                                "config_path": "soulxsinger/config/soulxsinger.yaml",
                                "prompt_wav_path": str(effective_reference),
                                "prompt_metadata_path": str(prompt_meta),
                                "target_metadata_path": str(target_path),
                                "phoneset_path": "soulxsinger/utils/phoneme/phone_set.json",
                                "save_dir": str(save_dir),
                                "pitch_shift": pitch_shift,
                                "auto_shift": auto_shift,
                                "control": control_mode,
                            },
                            cancellation=cancellation,
                        )
                        self.last_stage_timings_ms = dict(reply.get("stage_timings_ms") or {})
                        used_warm = True
                    except SoulXWorkerProtocolError as exc:
                        logger.warning("SoulX warm worker failed during SVS; falling back to CLI: %s", exc)
                if not used_warm:
                    _run_checked(cmd, cancellation, self.repo, env, "SoulX-Singer inference")
                if progress:
                    progress(0.78, "collecting SoulX-Singer output")
            generated = save_dir / "generated.wav"
            if not generated.exists():
                raise EngineUnavailable(f"SoulX-Singer completed without output: {generated}")
            if not used_warm and not _generated_wav_is_usable(generated):
                raise EngineUnavailable(f"SoulX-Singer produced unreadable, non-finite, or silent output: {generated}")
            _trim_score_preroll(generated, output_path, keep_preroll_s=min(SCORE_PREROLL_S, keep_preroll_val))
            if used_warm:
                self._worker.finish_activity()
        return output_path

    def _extract_f0_with_preprocess(self, audio: Path, work_dir: Path, cancellation: CancellationToken | None = None, progress=None, *, language: str = "Mandarin") -> Path:
        audio = _clean_path(audio)
        work_dir = _clean_path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        canonical_language = _canonical_language(language)
        cache_path = _cached_artifact(audio, "f0", canonical_language, self.repo, self.device, ".npy")
        if _cache_hit(cache_path, _valid_f0_cache):
            return cache_path
        staged_audio = work_dir / f"f0_input{audio.suffix or '.wav'}"
        shutil.copyfile(audio, staged_audio)
        cmd = [
            _clean_python_executable(),
            "-m",
            "preprocess.pipeline",
            "--audio_path",
            str(staged_audio),
            "--save_dir",
            str(work_dir),
            "--language",
            canonical_language,
            "--device",
            self.device,
            "--vocal_sep",
            "False",
            "--midi_transcribe",
            "False",
        ]
        env = _soulx_subprocess_env(self.repo)
        _run_checked(cmd, cancellation, self.repo, env, "SoulX F0 preprocessing")
        f0 = work_dir / "vocal_f0.npy"
        if not f0.exists():
            raise EngineUnavailable(f"F0 extraction did not produce {f0}")
        return _best_effort_atomic_copy(f0, cache_path)

    def convert_voice(self, source_audio: Path, reference_voice: Path, output_path: Path, cancellation: CancellationToken | None = None, progress=None, pitch_shift: int = 0, auto_shift: bool = False, *, language: str = "Mandarin") -> Path:
        self._require()
        model = self._model_path(svc=True)
        output_path = _clean_path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        source_audio = _clean_path(source_audio)
        effective_reference = _clean_path(prepare_normalized_reference(_clean_path(reference_voice)))
        effective_auto_shift = bool(auto_shift and int(pitch_shift) == 0)
        with tempfile.TemporaryDirectory(prefix="bdf-studio-svc-") as tmp:
            tmpdir = _clean_path(tmp)
            if progress:
                progress(0.08, "waiting for SoulX-Singer-SVC VRAM slot")
            with self._acquire_vram("soulx-singer-svc", 5.5, "svc", cancellation=cancellation):
                if progress:
                    progress(0.12, "extracting reference-voice F0")
                prompt_f0 = _clean_path(self._extract_f0_with_preprocess(effective_reference, tmpdir / "prompt", cancellation, language=language))
                if progress:
                    progress(0.26, "extracting source-voice F0")
                target_f0 = _clean_path(self._extract_f0_with_preprocess(source_audio, tmpdir / "target", cancellation, language=language))
                if progress:
                    progress(0.40, "preparing SoulX-Singer-SVC inference")
                save_dir = tmpdir / "generated"
                env = _soulx_subprocess_env(self.repo)
                precision_label, use_fp16 = resolve_soulx_precision(self.device)
                # Match SVS precision: exact source/reference F0 conditioning is part
                # of the conversion contract and is not an optional quality tradeoff.
                cmd = [
                    _clean_python_executable(),
                    "-m",
                    "cli.inference_svc",
                    "--device",
                    self.device,
                    "--model_path",
                    str(model),
                    "--config",
                    "soulxsinger/config/soulxsinger.yaml",
                    "--prompt_wav_path",
                    str(effective_reference),
                    "--target_wav_path",
                    str(source_audio),
                    "--prompt_f0_path",
                    str(prompt_f0),
                    "--target_f0_path",
                    str(target_f0),
                    "--save_dir",
                    str(save_dir),
                    "--pitch_shift",
                    str(int(pitch_shift)),
                ]
                if effective_auto_shift:
                    cmd.append("--auto_shift")
                if use_fp16:
                    cmd.append("--fp16")
                if progress:
                    progress(0.46, "running SoulX-Singer-SVC inference")
                used_warm = False
                if self._should_use_warm_worker():
                    try:
                        reply = self._worker.request(
                            {
                                "op": "convert_voice",
                                "repo": str(self.repo),
                                "device": self.device,
                                "precision": precision_label,
                                "model_path": str(model),
                                "config_path": "soulxsinger/config/soulxsinger.yaml",
                                "prompt_wav_path": str(effective_reference),
                                "target_wav_path": str(source_audio),
                                "prompt_f0_path": str(prompt_f0),
                                "target_f0_path": str(target_f0),
                                "save_dir": str(save_dir),
                                "pitch_shift": int(pitch_shift),
                                "auto_shift": effective_auto_shift,
                            },
                            cancellation=cancellation,
                        )
                        self.last_stage_timings_ms = dict(reply.get("stage_timings_ms") or {})
                        used_warm = True
                    except SoulXWorkerProtocolError as exc:
                        logger.warning("SoulX warm worker failed during SVC; falling back to CLI: %s", exc)
                if not used_warm:
                    _run_checked(cmd, cancellation, self.repo, env, "SoulX-Singer-SVC inference")
                if progress:
                    progress(0.78, "collecting SoulX-Singer-SVC output")
            generated = save_dir / "generated.wav"
            if not generated.exists():
                raise EngineUnavailable(f"SoulX-Singer-SVC completed without output: {generated}")
            if not used_warm and not _generated_wav_is_usable(generated):
                raise EngineUnavailable(f"SoulX-Singer-SVC produced unreadable, non-finite, or silent output: {generated}")
            atomic_copy_file(generated, output_path)
            if used_warm:
                self._worker.finish_activity()
        return output_path
