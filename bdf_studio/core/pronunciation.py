"""Dictionary-backed Mandarin/Cantonese pronunciation selection.

The candidates in this module are deliberately evidence-based: Mandarin readings come
from pypinyin's heteronym dictionary and Cantonese readings are attested in the
rime-cantonese data bundled with pycantonese. BDF Studio does not infer missing readings.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from pypinyin import Style, pinyin

from bdf_studio.core.freeze import FrozenTrackLockError
from bdf_studio.core.models import Project, effective_note_language
from bdf_studio.core.phonemes import (
    YUE_CODAS,
    YUE_NUCLEI,
    YUE_ONSETS,
    ZH_INITIALS,
    PhonemeToken,
    _is_vowel,
    _split_pinyin,
    soulx_mandarin_tone3,
    timed_phonemes,
    tokens_from_symbols,
)
from bdf_studio.core.platform_utils import env_get

MAX_CANTONESE_CANDIDATES = 10


def _is_han_char(char: str) -> bool:
    return "\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff"


@lru_cache(maxsize=1)
def soulx_phoneset() -> frozenset[str]:
    """Load the live SoulX phoneset when available, with a pinned Apache-2.0 fallback."""
    from bdf_studio.core.engine_env import external_dir

    candidates = []
    configured = env_get("BDF_STUDIO_SOULX_REPO")
    if configured:
        candidates.append(Path(configured).expanduser() / "soulxsinger/utils/phoneme/phone_set.json")
    candidates.append(external_dir() / "SoulX-Singer" / "soulxsinger/utils/phoneme/phone_set.json")
    candidates.append(Path(__file__).resolve().parent.parent / "resources" / "soulx_phone_set.json")
    for path in candidates:
        try:
            if path.exists():
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, list):
                    return frozenset(str(item) for item in payload)
        except (OSError, json.JSONDecodeError):
            continue
    return frozenset()


def _renderable_token(token: str) -> bool:
    phoneset = soulx_phoneset()
    return token in phoneset


class PronunciationError(ValueError):
    """Raised when a lyric/language pair has no truthful pronunciation candidates."""


def _single_han_lyric(lyric: str) -> str:
    text = str(lyric or "").strip()
    if len(text) != 1 or not _is_han_char(text):
        raise PronunciationError("pronunciation selection requires exactly one Han lyric character")
    return text


def pronunciation_language_family(language: str) -> str:
    value = str(language or "").lower()
    if value in {"zh", "zh-cn", "mandarin", "cmn", "mixed", "multilingual", "zh-en", "en-zh"}:
        return "zh"
    if value in {"yue", "cantonese", "zh-hk", "mixed-yue", "yue-en", "en-yue", "cantonese-english"}:
        return "yue"
    raise PronunciationError(f"pronunciation selection supports Mandarin or Cantonese notes, not language: {language}")


def _normalize_mandarin_tone3(raw: str) -> str | None:
    return soulx_mandarin_tone3(raw)


def _mandarin_candidates(char: str) -> list[dict[str, Any]]:
    tone3_rows = pinyin(char, style=Style.TONE3, heteronym=True, errors=lambda value: [])
    marked_rows = pinyin(char, style=Style.TONE, heteronym=True, errors=lambda value: [])
    if not tone3_rows or not tone3_rows[0]:
        raise PronunciationError(f"no Mandarin dictionary pronunciation found for '{char}'")
    marked = marked_rows[0] if marked_rows else []
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(tone3_rows[0]):
        syllable = _normalize_mandarin_tone3(raw)
        if not syllable or syllable in seen:
            continue
        seen.add(syllable)
        label = marked[index] if index < len(marked) else syllable
        candidates.append({
            "syllable": syllable,
            "label": label,
            "token": f"zh_{syllable}",
            "is_default": not candidates,
            "source": "pypinyin heteronym dictionary",
            "renderable": _renderable_token(f"zh_{syllable}"),
        })
    if not candidates:
        raise PronunciationError(f"no valid Mandarin dictionary pronunciation found for '{char}'")
    return candidates


@lru_cache(maxsize=1)
def _rime_cantonese_entries() -> dict[str, str]:
    import pycantonese

    path = Path(pycantonese.__file__).parent / "data" / "rime_cantonese" / "chars_to_jyutping.json"
    if not path.exists():
        raise PronunciationError("pycantonese rime-cantonese pronunciation data is missing")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PronunciationError("pycantonese rime-cantonese pronunciation data is unreadable") from exc
    if not isinstance(payload, dict):
        raise PronunciationError("pycantonese rime-cantonese pronunciation data is malformed")
    return {str(key): str(value) for key, value in payload.items() if str(value).strip()}


def _valid_jyutping_syllable(raw: str) -> str | None:
    text = str(raw or "").strip().lower()
    if not re.fullmatch(r"[a-z]+[1-6]", text):
        return None
    try:
        from pycantonese import parse_jyutping

        parsed = parse_jyutping(text)
    except (ImportError, ValueError, TypeError):
        return None
    return text if parsed else None


@lru_cache(maxsize=512)
def _cantonese_candidate_tuple(char: str) -> tuple[tuple[str, int], ...]:
    entries = _rime_cantonese_entries()
    counts: dict[str, int] = {}
    for key, value in entries.items():
        if char not in key:
            continue
        parts = value.split()
        # rime-cantonese values are space-separated syllables. Only entries whose
        # syllable count aligns one-to-one with Han characters can attribute a
        # reading to the exact occurrence without guessing segmentation.
        if len(parts) != len(key) or not all(_is_han_char(item) for item in key):
            continue
        for index, item in enumerate(key):
            if item != char:
                continue
            syllable = _valid_jyutping_syllable(parts[index])
            if syllable:
                counts[syllable] = counts.get(syllable, 0) + 1
    return tuple(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _cantonese_candidates(char: str) -> list[dict[str, Any]]:
    entries = _rime_cantonese_entries()
    exact = _valid_jyutping_syllable(entries.get(char, "").split()[0] if entries.get(char) else "")
    mined = list(_cantonese_candidate_tuple(char))
    ordered: list[str] = []
    if exact:
        ordered.append(exact)
    for syllable, _count in mined:
        if syllable not in ordered:
            ordered.append(syllable)
    ordered = ordered[:MAX_CANTONESE_CANDIDATES]
    if not ordered:
        raise PronunciationError(f"no attested Cantonese dictionary pronunciation found for '{char}'")
    return [
        {
            "syllable": syllable,
            "label": syllable,
            "token": f"yue_{syllable}",
            "is_default": index == 0,
            "source": "pycantonese rime-cantonese dictionary",
            "renderable": _renderable_token(f"yue_{syllable}"),
        }
        for index, syllable in enumerate(ordered)
    ]


def pronunciation_candidates(lyric: str, language: str) -> list[dict[str, Any]]:
    """Return real dictionary-backed syllable candidates for one Han lyric character."""
    char = _single_han_lyric(lyric)
    family = pronunciation_language_family(language)
    return _mandarin_candidates(char) if family == "zh" else _cantonese_candidates(char)


def _candidate_lookup(lyric: str, language: str, requested: str) -> dict[str, Any]:
    family = pronunciation_language_family(language)
    value = str(requested or "").strip().lower()
    if value.startswith("zh_"):
        if family != "zh":
            raise PronunciationError(f"'{requested}' is not an attested dictionary pronunciation for lyric '{lyric}'")
        value = value[3:]
    elif value.startswith("yue_"):
        if family != "yue":
            raise PronunciationError(f"'{requested}' is not an attested dictionary pronunciation for lyric '{lyric}'")
        value = value[4:]
    if not value:
        raise PronunciationError("pronunciation syllable must not be empty")
    if family == "zh":
        norm_input = value.replace("ü", "u:").replace("v", "u:")
        if not re.fullmatch(r"[a-z:]+[1-5]", norm_input):
            raise PronunciationError(f"'{requested}' is not an attested dictionary pronunciation for lyric '{lyric}'")
        normalized = _normalize_mandarin_tone3(norm_input)
    else:
        if not re.fullmatch(r"[a-z]+[1-6]", value):
            raise PronunciationError(f"'{requested}' is not an attested dictionary pronunciation for lyric '{lyric}'")
        normalized = None
    for candidate in pronunciation_candidates(lyric, language):
        syllable = candidate["syllable"].lower()
        token = candidate["token"].lower()
        if value in {syllable, token}:
            return candidate
        if normalized and normalized == syllable:
            return candidate
        if normalized and f"zh_{normalized}" == token:
            return candidate
    raise PronunciationError(f"'{requested}' is not an attested dictionary pronunciation for lyric '{lyric}'")


def _is_diffsinger_track(track) -> bool:
    engine = str(getattr(track, "vocal_engine", "auto") or "auto").strip().lower()
    if engine == "diffsinger":
        return True
    if engine == "soulx":
        return False
    return bool(str(getattr(track, "diffsinger_voicebank_id", "") or "").strip())


def _split_pinyin_ascii(base_syl: str) -> list[PhonemeToken]:
    if base_syl in {"zhi", "chi", "shi", "ri", "zi", "ci", "si"}:
        initial = base_syl[:2] if base_syl.startswith(("zh", "ch", "sh")) else base_syl[:1]
        return [PhonemeToken(symbol=initial, is_vowel=False), PhonemeToken(symbol=base_syl[len(initial):], is_vowel=True)]
    for candidate in ("zh", "ch", "sh"):
        if base_syl.startswith(candidate) and len(base_syl) > len(candidate):
            return [PhonemeToken(symbol=candidate, is_vowel=False), PhonemeToken(symbol=base_syl[len(candidate):], is_vowel=True)]
    if base_syl and base_syl[0] in ZH_INITIALS and len(base_syl) > 1:
        return [PhonemeToken(symbol=base_syl[0], is_vowel=False), PhonemeToken(symbol=base_syl[1:], is_vowel=True)]
    return [PhonemeToken(symbol=base_syl, is_vowel=True)]


def _split_jyutping_ascii(syllable: str) -> list[PhonemeToken]:
    try:
        from pycantonese import parse_jyutping

        parsed = parse_jyutping(syllable)
    except Exception:
        parsed = []
    if parsed:
        unit = parsed[0]
        tokens: list[PhonemeToken] = []
        if unit.onset:
            tokens.append(PhonemeToken(symbol=unit.onset, is_vowel=False))
        tokens.append(PhonemeToken(symbol=unit.nucleus, is_vowel=True))
        if unit.coda:
            tokens.append(PhonemeToken(symbol=unit.coda, is_vowel=False))
        return tokens
    return [PhonemeToken(symbol=re.sub(r"\d+$", "", syllable), is_vowel=True)]


def _diffsinger_override_tokens(track, language: str, candidate: dict[str, Any]) -> list[PhonemeToken]:
    family = pronunciation_language_family(language)
    syllable = str(candidate["syllable"]).strip().lower()
    base_syl = re.sub(r"\d+$", "", syllable).replace("u:", "v").replace("ü", "v")
    if family == "zh":
        ascii_parts = _split_pinyin_ascii(base_syl)
        try:
            ipa_parts = [PhonemeToken(symbol=sym, is_vowel=_is_vowel(sym)) for sym in _split_pinyin(base_syl)]
        except Exception:
            ipa_parts = []
        lookup_keys = [syllable, base_syl, f"{family}/{base_syl}"]
    else:
        ascii_parts = _split_jyutping_ascii(syllable)
        ipa_parts = []
        try:
            from pycantonese import parse_jyutping

            parsed = parse_jyutping(syllable)
            if parsed:
                unit = parsed[0]
                if unit.onset and unit.onset in YUE_ONSETS:
                    ipa_parts.append(PhonemeToken(symbol=YUE_ONSETS[unit.onset], is_vowel=False))
                if unit.nucleus in YUE_NUCLEI:
                    ipa_parts.append(PhonemeToken(symbol=YUE_NUCLEI[unit.nucleus], is_vowel=True))
                if unit.coda and unit.coda in YUE_CODAS:
                    ipa_parts.append(PhonemeToken(symbol=YUE_CODAS[unit.coda], is_vowel=False))
        except Exception:
            ipa_parts = []
        lookup_keys = [syllable, base_syl, f"{family}/{syllable}", f"{family}/{base_syl}"]

    res = None
    try:
        from bdf_studio.core.desktop_logging import default_data_dir
        from bdf_studio.core.diffsinger_library import DiffSingerLibrary
        from bdf_studio.engines.diffsinger_phonemes import load_voicebank_phoneme_resources

        lib = DiffSingerLibrary(data_dir=default_data_dir())
        vb_id = str(getattr(track, "diffsinger_voicebank_id", "") or "").strip()
        vb = lib.get_voicebank(vb_id) if vb_id else lib.select_voicebank()
        res = load_voicebank_phoneme_resources(vb)
    except Exception:
        res = None

    if res is not None:
        res.ensure_language_loaded(family)
        entries = res.entries_by_lang.get(family) or {}
        if not entries:
            res.ensure_language_loaded("default")
            entries = res.entries_by_lang.get("default") or {}
        for key in lookup_keys:
            if key in entries and entries[key]:
                tokens = [PhonemeToken(symbol=sym, is_vowel=res.is_vowel(sym)) for sym in entries[key]]
                if not any(tok.is_vowel for tok in tokens):
                    tokens[-1] = PhonemeToken(symbol=tokens[-1].symbol, is_vowel=True)
                return tokens
        for parts in (ascii_parts, ipa_parts):
            if not parts:
                continue
            normalized = [res.normalize_symbol(tok.symbol, family) or res.normalize_symbol(tok.symbol, "") for tok in parts]
            if all(sym is not None for sym in normalized):
                tokens = [
                    PhonemeToken(symbol=str(sym), is_vowel=res.is_vowel(str(sym)) or tok.is_vowel)
                    for sym, tok in zip(normalized, parts, strict=False)
                ]
                if not any(tok.is_vowel for tok in tokens):
                    tokens[-1] = PhonemeToken(symbol=tokens[-1].symbol, is_vowel=True)
                return tokens

    return ascii_parts


def apply_pronunciation_override(project: Project, track_id: str, note_id: str, syllable: str):
    """Apply a validated syllable-level pronunciation override to one note.

    SoulX Mandarin/Cantonese custom overrides use syllable-level ``zh_*``/``yue_*``
    tokens, while DiffSinger tracks resolve against the voicebank dictionary or
    sub-syllable onset/final tokens instead of being limited to SoulX phoneset checks.
    """
    track = project.track(track_id)
    if track.frozen is not None:
        raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before editing pronunciation")
    note = track.note(note_id)
    language = effective_note_language(note, track)
    candidate = _candidate_lookup(note.lyric, language, syllable)
    duration_ms = project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0
    if _is_diffsinger_track(track):
        tokens = _diffsinger_override_tokens(track, language, candidate)
        note.phonemes = timed_phonemes(tokens, duration_ms)
    else:
        if candidate.get("renderable") is False:
            raise PronunciationError(f"pronunciation '{candidate['syllable']}' is attested but unavailable in the SoulX phoneset; choose a renderable reading or reset")
        note.phonemes = timed_phonemes([PhonemeToken(symbol=candidate["token"], is_vowel=True)], duration_ms)
    project.touch()
    return note


def apply_manual_phoneme_override(project: Project, track_id: str, note_id: str, symbols: list[str]):
    """Apply validated arbitrary manual phoneme symbols using exact project timing."""
    track = project.track(track_id)
    if track.frozen is not None:
        raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before editing pronunciation")
    note = track.note(note_id)
    tokens = tokens_from_symbols(list(symbols))
    duration_ms = project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0
    note.phonemes = timed_phonemes(tokens, duration_ms)
    project.touch()
    return note


def reset_pronunciation_override(project: Project, track_id: str, note_id: str):
    """Clear manual pronunciation timing so the normal lyric tokenizer is used again."""
    track = project.track(track_id)
    if track.frozen is not None:
        raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before editing pronunciation")
    note = track.note(note_id)
    note.phonemes = []
    project.touch()
    return note


def pronunciation_payload(note) -> dict[str, Any]:
    """Return compact UI/agent metadata about the current phoneme override state."""
    return {
        "note_id": note.id,
        "lyric": note.lyric,
        "phonemes": [phoneme.model_dump(mode="json") for phoneme in note.phonemes],
        "symbols": [phoneme.symbol for phoneme in note.phonemes],
    }
