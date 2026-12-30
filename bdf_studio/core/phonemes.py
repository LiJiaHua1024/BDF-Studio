from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from pypinyin import Style, lazy_pinyin

from .japanese_kanji import convert_japanese_kanji_to_hiragana
from .models import Note, Phoneme


class PhonemeError(ValueError):
    pass


def soulx_mandarin_tone3(raw: str) -> str | None:
    """Normalize one pypinyin tone-numbered syllable to SoulX's upstream spelling.

    pypinyin writes ü as ``v`` (or occasionally ``ü``), while SoulX's public
    syllable phoneset writes the same vowel as ``u:`` (for example ``lu:4``).
    """
    text = str(raw or "").strip().lower().replace("ü", "u:").replace("v", "u:")
    match = re.fullmatch(r"([a-z:]+)([1-5]?)", text)
    if not match:
        return None
    base, tone = match.groups()
    if not base or base.count(":") > 1 or (":" in base and "u:" not in base):
        return None
    return f"{base}{tone or '5'}"


@dataclass(frozen=True)
class PhonemeToken:
    symbol: str
    is_vowel: bool = False


ZH_INITIALS = {
    "b": "p", "p": "pʰ", "m": "m", "f": "f",
    "d": "t", "t": "tʰ", "n": "n", "l": "l",
    "g": "k", "k": "kʰ", "h": "x",
    "j": "tɕ", "q": "tɕʰ", "x": "ɕ",
    "zh": "ʈʂ", "ch": "ʈʂʰ", "sh": "ʂ", "r": "ɻ",
    "z": "ts", "c": "tsʰ", "s": "s",
}

# Finals are represented in a compact IPA-like inventory understood by BDF Studio's
# score payload. The engine adapter may translate them to the exact phoneset of a
# given checkpoint, but unknown input is never replaced with a placeholder vowel.
ZH_FINALS = {
    "a": "a", "o": "o", "e": "ɤ", "i": "i", "u": "u", "v": "y", "ü": "y",
    "ai": "ai", "ei": "ei", "ao": "au", "ou": "ou",
    "an": "an", "en": "ən", "ang": "aŋ", "eng": "əŋ", "ong": "ʊŋ",
    "ia": "ia", "ie": "iɛ", "iao": "iau", "iu": "iou", "iou": "iou",
    "ian": "iɛn", "in": "in", "iang": "iaŋ", "ing": "iŋ", "iong": "iʊŋ",
    "ua": "ua", "uo": "uo", "uai": "uai", "ui": "uei", "uei": "uei",
    "uan": "uan", "un": "uən", "uang": "uaŋ", "ueng": "uəŋ",
    "ve": "yɛ", "ue": "yɛ", "van": "yɛn", "vn": "yn", "er": "aɻ",
}

ZERO_INITIAL_SYLLABLES = {
    "yi": "i", "yin": "in", "ying": "ing", "ya": "ia", "ye": "ie", "yao": "iao",
    "you": "iou", "yan": "ian", "yang": "iang", "yong": "iong",
    "wu": "u", "wa": "ua", "wo": "uo", "wai": "uai", "wei": "uei",
    "wan": "uan", "wen": "un", "wang": "uang", "weng": "ueng",
    "yu": "v", "yue": "ve", "yuan": "van", "yun": "vn", "yo": "o",
    "n": "en", "ng": "en", "hng": "en", "m": "m̩", "hm": "m̩",
}

APICAL_SYLLABLES = {"zhi", "chi", "shi", "ri", "zi", "ci", "si"}

EN_LEXICON = {
    "a": ["ə"], "i": ["aɪ"], "you": ["j", "u"], "the": ["ð", "ə"],
    "love": ["l", "ʌ", "v"], "me": ["m", "i"], "we": ["w", "i"],
    "hello": ["h", "ə", "l", "oʊ"], "world": ["w", "ɝ", "l", "d"],
    "sing": ["s", "ɪ", "ŋ"], "song": ["s", "ɔ", "ŋ"], "star": ["s", "t", "ɑ", "r"],
    "sky": ["s", "k", "aɪ"], "dream": ["d", "r", "i", "m"],
    "heart": ["h", "ɑ", "r", "t"], "time": ["t", "aɪ", "m"],
    "light": ["l", "aɪ", "t"], "night": ["n", "aɪ", "t"],
    "forever": ["f", "ɔ", "r", "ɛ", "v", "ɝ"], "moon": ["m", "u", "n"],
    "oh": ["oʊ"], "ah": ["ɑ"], "uh": ["ʌ"], "yeah": ["j", "æ"],
    "la": ["l", "ɑ"], "na": ["n", "ɑ"], "hmm": ["h", "ə", "m"], "mm": ["m", "ə"],
}

KANA_ROMAJI = {
    "a": ["a"], "i": ["i"], "u": ["ɯ"], "e": ["e"], "o": ["o"],
    "ka": ["k", "a"], "ki": ["k", "i"], "ku": ["k", "ɯ"], "ke": ["k", "e"], "ko": ["k", "o"],
    "sa": ["s", "a"], "shi": ["ɕ", "i"], "su": ["s", "ɯ"], "se": ["s", "e"], "so": ["s", "o"],
    "ta": ["t", "a"], "chi": ["tɕ", "i"], "tsu": ["ts", "ɯ"], "te": ["t", "e"], "to": ["t", "o"],
    "na": ["n", "a"], "ni": ["n", "i"], "nu": ["n", "ɯ"], "ne": ["n", "e"], "no": ["n", "o"],
    "ha": ["h", "a"], "hi": ["ç", "i"], "fu": ["ɸ", "ɯ"], "he": ["h", "e"], "ho": ["h", "o"],
    "ma": ["m", "a"], "mi": ["m", "i"], "mu": ["m", "ɯ"], "me": ["m", "e"], "mo": ["m", "o"],
    "ya": ["j", "a"], "yu": ["j", "ɯ"], "yo": ["j", "o"],
    "ra": ["ɾ", "a"], "ri": ["ɾ", "i"], "ru": ["ɾ", "ɯ"], "re": ["ɾ", "e"], "ro": ["ɾ", "o"],
    "wa": ["w", "a"], "wo": ["o"], "n": ["ɴ"],
}

VOWEL_CANONICAL = {
    "a", "e", "i", "o", "u", "y", "ɯ", "ɤ", "ə", "ɛ", "ʊ", "ɔ", "ɑ", "ʌ", "ɪ", "ɝ", "ɒ", "æ", "ɚ",
}
VOWEL_CHARS = set("aeiouyɯɤəɛʊɔɑʌɪɝɒɐœɵæɚ")
_ARPABET_VOWELS = frozenset({
    "aa", "ae", "ah", "ao", "aw", "ax", "ay", "eh", "er", "ey",
    "ih", "ix", "iy", "ow", "oy", "uh", "uw", "ux",
})


_PALATAL_CONSONANTS = frozenset({
    "ky", "gy", "ny", "hy", "by", "py", "my", "ry", "dy", "ty", "sy", "zy", "cy", "jy", "fy", "vy", "wy",
})


def _is_vowel(symbol: str) -> bool:
    prefix = symbol.rsplit("/", 1)[0].lower() if "/" in symbol else ""
    core = symbol.rsplit("/", 1)[-1]
    bare = re.sub(r"\d+$", "", core)
    bare_lower = bare.lower()
    if bare == "Y" or bare_lower in _PALATAL_CONSONANTS or (
        bare_lower.endswith("y") and len(bare_lower) >= 2 and not any(ch in (VOWEL_CHARS - {"y", "Y"}) for ch in bare_lower)
    ):
        return False
    if bare_lower == "y" and prefix in {"en", "ja", "zh"}:
        return False
    if bare_lower in _ARPABET_VOWELS:
        return True
    return core in {"ʂɻ̩", "sɿ", "m̩", "ŋ̩", "ɴ"} or any(ch in VOWEL_CHARS for ch in core)


def track_allows_flexible_phoneme_timing(track) -> bool:
    """Return whether a vocal track targets DiffSinger flexible phoneme boundaries."""
    engine = str(getattr(track, "vocal_engine", "auto") or "auto").strip().lower()
    if engine == "diffsinger":
        return True
    if engine == "soulx":
        return False
    if str(getattr(track, "diffsinger_voicebank_id", "") or "").strip():
        return True
    lang = str(getattr(track, "diffsinger_language", "") or getattr(track, "language", "") or "").strip().lower()
    return lang in {"ja", "jp", "japanese"}


def _is_cjk(char: str) -> bool:
    return "\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff"


def _split_pinyin(syllable: str) -> list[str]:
    syllable = syllable.lower().replace("u:", "v").replace("ü", "v")
    if syllable in APICAL_SYLLABLES:
        if syllable.startswith(("zh", "ch", "sh")):
            initial = syllable[:2]
        else:
            initial = syllable[0]
        apical = "ʂɻ̩" if syllable in {"zhi", "chi", "shi", "ri"} else "sɿ"
        return [ZH_INITIALS[initial], apical]
    if syllable in ZERO_INITIAL_SYLLABLES:
        final = ZERO_INITIAL_SYLLABLES[syllable]
        if final == "m̩":
            return ["m̩"]
        if final not in ZH_FINALS:
            raise PhonemeError(f"unsupported Mandarin final: {final}")
        return [ZH_FINALS[final]]
    initial = ""
    final = syllable
    for candidate in ("zh", "ch", "sh"):
        if syllable.startswith(candidate):
            initial = candidate
            final = syllable[len(candidate):]
            break
    if not initial and syllable and syllable[0] in ZH_INITIALS:
        # Choose the longest legal final rather than blindly treating the first letter
        # as an initial; this handles syllables such as an/ang/en/eng correctly.
        for size in range(len(syllable), 0, -1):
            possible_final = syllable[1:size] or syllable[1:]
            if syllable[0] in ZH_INITIALS and possible_final in ZH_FINALS:
                initial = syllable[0]
                final = possible_final
                break
        else:
            initial = syllable[0]
            final = syllable[1:]
    if initial and initial not in ZH_INITIALS:
        raise PhonemeError(f"unsupported Mandarin initial: {initial}")
    if initial in {"j", "q", "x"} and final in {"u", "ue", "uan", "un"}:
        final = {"u": "v", "ue": "ve", "uan": "van", "un": "vn"}[final]
    if final not in ZH_FINALS:
        raise PhonemeError(f"unsupported Mandarin final in syllable '{syllable}'")
    pieces = []
    if initial:
        pieces.append(ZH_INITIALS[initial])
    pieces.append(ZH_FINALS[final])
    return pieces


def mandarin_tokens(text: str) -> list[PhonemeToken]:
    tokens: list[PhonemeToken] = []
    cjk_run: list[str] = []

    def _flush_run() -> None:
        if not cjk_run:
            return
        chunk = "".join(cjk_run)
        cjk_run.clear()
        pinyins = lazy_pinyin(chunk, style=Style.NORMAL, errors=lambda x: [])
        if len(pinyins) != len(chunk) or any(not item for item in pinyins):
            for ch in chunk:
                single = lazy_pinyin(ch, style=Style.NORMAL, errors=lambda x: [])
                if not single or not single[0]:
                    raise PhonemeError(f"no Mandarin pronunciation found for '{ch}'")
                for symbol in _split_pinyin(single[0]):
                    tokens.append(PhonemeToken(symbol=symbol, is_vowel=_is_vowel(symbol)))
            return
        for syllable in pinyins:
            for symbol in _split_pinyin(syllable):
                tokens.append(PhonemeToken(symbol=symbol, is_vowel=_is_vowel(symbol)))

    for char in text:
        if char.isspace() or char in "，。！？、,.!?":
            _flush_run()
            continue
        if not _is_cjk(char):
            raise PhonemeError(f"Mandarin lyrics contain unsupported character '{char}'")
        cjk_run.append(char)
    _flush_run()
    if not tokens:
        raise PhonemeError(f"no Mandarin phonemes could be derived from '{text}'")
    return tokens


@lru_cache(maxsize=1)
def _cmudict():
    try:
        import cmudict  # type: ignore

        return cmudict.dict()
    except Exception:
        return None


def _rule_based_english(word: str) -> list[str]:
    """Small deterministic fallback for English when CMUdict is unavailable.

    It is intentionally conservative and deterministic. Production installations should
    install `cmudict` or espeak-ng; the fallback still never substitutes unknown lyrics
    with a canonical placeholder syllable.
    """
    out: list[str] = []
    i = 0
    while i < len(word):
        rest = word[i:]
        if rest.startswith("tion"):
            out.extend(["ʃ", "ən"])
            i += 4
        elif rest.startswith("th"):
            out.extend(["θ"])
            i += 2
        elif rest.startswith("sh"):
            out.extend(["ʃ"])
            i += 2
        elif rest.startswith("ch"):
            out.extend(["tʃ"])
            i += 2
        elif rest.startswith("ph"):
            out.extend(["f"])
            i += 2
        elif rest.startswith("ee") or rest.startswith("ea"):
            out.extend(["i"])
            i += 2
        elif rest.startswith("oo"):
            out.extend(["u"])
            i += 2
        elif rest.startswith("ai") or rest.startswith("ay"):
            out.extend(["eɪ"])
            i += 2
        elif rest.startswith("ow") or rest.startswith("ou"):
            out.extend(["aʊ"])
            i += 2
        elif rest.startswith("ck"):
            out.extend(["k"])
            i += 2
        elif rest.startswith("oy") or rest.startswith("oi"):
            out.extend(["ɔɪ"])
            i += 2
        else:
            ch = word[i]
            if ch == "'" and 0 < i < len(word) - 1 and word[i - 1].isalpha() and word[i + 1].isalpha():
                i += 1
                continue
            if ch == "h" and i > 0 and i == len(word) - 1 and word[i - 1] in "aeiouy":
                i += 1
                continue
            if i + 1 < len(word) and word[i + 1] == ch and ch in "bcdfgklmnprstvz":
                i += 1
                continue
            if ch == "y" and not (i + 1 < len(word) and word[i + 1] in "aeiou"):
                out.append("aɪ" if len(word) == 1 else ("i" if i == len(word) - 1 else "ɪ"))
                i += 1
                continue
            simple = {
                "a": "æ", "e": "ɛ", "i": "ɪ", "o": "ɑ", "u": "ʌ", "y": "j",
                "b": "b", "c": "k", "d": "d", "f": "f", "g": "g", "h": "h", "j": "dʒ",
                "k": "k", "l": "l", "m": "m", "n": "n", "p": "p", "q": "k", "r": "r",
                "s": "s", "t": "t", "v": "v", "w": "w", "x": "ks", "z": "z",
            }.get(ch)
            if simple is None:
                raise PhonemeError(f"unsupported English character '{ch}' in '{word}'")
            out.append(simple)
            i += 1
    if out and not any(s != "y" and (_is_vowel(s) or s in _ARPABET_VOWELS) for s in out):
        out.append("ə")
    return out


_LATIN_SPECIAL_FOLD: dict[str, str] = {
    "ß": "ss",
    "ẞ": "SS",
    "æ": "a",
    "Æ": "A",
    "œ": "e",
    "Œ": "E",
    "ø": "o",
    "Ø": "O",
    "ð": "th",
    "Ð": "Th",
    "þ": "th",
    "Þ": "Th",
    "đ": "d",
    "Đ": "D",
    "ł": "l",
    "Ł": "L",
    "ı": "i",
}
_ENGLISH_WORD_PATTERN = r"'*[A-Za-z]+(?:'[A-Za-z]+)*'*"


def _fold_single_latin_extended_char(ch: str) -> str | None:
    if "A" <= ch <= "Z" or "a" <= ch <= "z":
        return ch
    mapped = _LATIN_SPECIAL_FOLD.get(ch)
    if mapped is not None:
        return mapped
    if not ("\u00c0" <= ch <= "\u024f" or "\u1e00" <= ch <= "\u1eff") or not ch.isalpha():
        return None
    decomposed = unicodedata.normalize("NFD", ch)
    base = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    if base and all("A" <= c <= "Z" or "a" <= c <= "z" for c in base):
        return base
    return None


def is_latin_lyric_letter(ch: str) -> bool:
    """Return True for ASCII or vetted Western Latin letters (excluding symbols/control chars)."""
    return _fold_single_latin_extended_char(ch) is not None


def fold_latin_lyric_text(text: str) -> str:
    """Deterministically normalize curly apostrophes and vetted Latin diacritics to ASCII.

    Non-Latin scripts, digits, symbols, quotes, and control characters are preserved
    verbatim so downstream character whitelist validation rejects them cleanly.
    """
    raw = unicodedata.normalize("NFC", str(text or ""))
    raw = raw.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    out: list[str] = []
    for ch in raw:
        folded = _fold_single_latin_extended_char(ch)
        out.append(folded if folded is not None else ch)
    return "".join(out)


def english_tokens(text: str) -> list[PhonemeToken]:
    normalized = fold_latin_lyric_text(text)
    remainder = re.sub(rf"{_ENGLISH_WORD_PATTERN}|[\s，。！？、,.!?]+", "", normalized)
    if remainder:
        raise PhonemeError(f"English lyrics contain unsupported character '{remainder[0]}'")
    raw_words = re.findall(_ENGLISH_WORD_PATTERN, normalized.lower())
    words = [w.strip("'") for w in raw_words if w.strip("'")]
    if not words:
        raise PhonemeError(f"no English words found in '{text}'")
    result: list[str] = []
    cmu = _cmudict()
    for word in words:
        if word in EN_LEXICON:
            result.extend(EN_LEXICON[word])
        elif cmu and word in cmu:
            # Strip lexical stress digits and keep ARPAbet symbols. They are stable,
            # explicitly validated, and preferable to inventing sounds.
            result.extend(re.sub(r"\d", "", phone).lower() for phone in cmu[word][0])
        else:
            result.extend(_rule_based_english(word))
    return [
        PhonemeToken(
            symbol=s,
            is_vowel=False if s == "y" else (_is_vowel(s) or s in _ARPABET_VOWELS),
        )
        for s in result
    ]


JA_MORA_PHONEMES: dict[str, list[str]] = {
    **KANA_ROMAJI,
    "ga": ["g", "a"], "gi": ["g", "i"], "gu": ["g", "ɯ"], "ge": ["g", "e"], "go": ["g", "o"],
    "za": ["z", "a"], "zi": ["dʑ", "i"], "ji": ["dʑ", "i"], "zu": ["z", "ɯ"], "ze": ["z", "e"], "zo": ["z", "o"],
    "da": ["d", "a"], "de": ["d", "e"], "do": ["d", "o"],
    "ba": ["b", "a"], "bi": ["b", "i"], "bu": ["b", "ɯ"], "be": ["b", "e"], "bo": ["b", "o"],
    "pa": ["p", "a"], "pi": ["p", "i"], "pu": ["p", "ɯ"], "pe": ["p", "e"], "po": ["p", "o"],
    "va": ["v", "a"], "vi": ["v", "i"], "vu": ["v", "ɯ"], "ve": ["v", "e"], "vo": ["v", "o"],
    "dya": ["dʑ", "a"], "dyu": ["dʑ", "ɯ"], "dyo": ["dʑ", "o"],
    "kya": ["k", "j", "a"], "kyu": ["k", "j", "ɯ"], "kyo": ["k", "j", "o"],
    "gya": ["g", "j", "a"], "gyu": ["g", "j", "ɯ"], "gyo": ["g", "j", "o"],
    "sha": ["ɕ", "a"], "shu": ["ɕ", "ɯ"], "sho": ["ɕ", "o"], "she": ["ɕ", "e"],
    "ja": ["dʑ", "a"], "ju": ["dʑ", "ɯ"], "jo": ["dʑ", "o"], "je": ["dʑ", "e"],
    "cha": ["tɕ", "a"], "chu": ["tɕ", "ɯ"], "cho": ["tɕ", "o"], "che": ["tɕ", "e"],
    "nya": ["n", "j", "a"], "nyu": ["n", "j", "ɯ"], "nyo": ["n", "j", "o"],
    "hya": ["ç", "j", "a"], "hyu": ["ç", "j", "ɯ"], "hyo": ["ç", "j", "o"],
    "bya": ["b", "j", "a"], "byu": ["b", "j", "ɯ"], "byo": ["b", "j", "o"],
    "pya": ["p", "j", "a"], "pyu": ["p", "j", "ɯ"], "pyo": ["p", "j", "o"],
    "mya": ["m", "j", "a"], "myu": ["m", "j", "ɯ"], "myo": ["m", "j", "o"],
    "rya": ["ɾ", "j", "a"], "ryu": ["ɾ", "j", "ɯ"], "ryo": ["ɾ", "j", "o"],
    "fa": ["ɸ", "a"], "fi": ["ɸ", "i"], "fe": ["ɸ", "e"], "fo": ["ɸ", "o"],
    "ti": ["t", "i"], "di": ["d", "i"], "tu": ["t", "ɯ"], "du": ["d", "ɯ"],
    "tsa": ["ts", "a"], "tsi": ["ts", "i"], "tse": ["ts", "e"], "tso": ["ts", "o"],
    "wi": ["w", "i"], "we": ["w", "e"], "wao": ["w", "o"],
    "si": ["ɕ", "i"], "hu": ["ɸ", "ɯ"],
    "cl": ["cl"],
}

_JA_HIRAGANA_DIGRAPHS: dict[str, str] = {
    "きゃ": "kya", "きゅ": "kyu", "きょ": "kyo",
    "ぎゃ": "gya", "ぎゅ": "gyu", "ぎょ": "gyo",
    "しゃ": "sha", "しゅ": "shu", "しょ": "sho", "しぇ": "she",
    "じゃ": "ja", "じゅ": "ju", "じょ": "jo", "じぇ": "je",
    "ちゃ": "cha", "ちゅ": "chu", "ちょ": "cho", "ちぇ": "che",
    "ぢゃ": "ja", "ぢゅ": "ju", "ぢょ": "jo",
    "にゃ": "nya", "にゅ": "nyu", "にょ": "nyo",
    "ひゃ": "hya", "ひゅ": "hyu", "ひょ": "hyo",
    "びゃ": "bya", "びゅ": "byu", "びょ": "byo",
    "ぴゃ": "pya", "ぴゅ": "pyu", "ぴょ": "pyo",
    "みゃ": "mya", "みゅ": "myu", "みょ": "myo",
    "りゃ": "rya", "りゅ": "ryu", "りょ": "ryo",
    "ふぁ": "fa", "ふぃ": "fi", "ふぇ": "fe", "ふぉ": "fo",
    "てぃ": "ti", "でぃ": "di", "とぅ": "tu", "どぅ": "du",
    "つぁ": "tsa", "つぃ": "tsi", "つぇ": "tse", "つぉ": "tso",
    "うぃ": "wi", "うぇ": "we", "うぉ": "wo",
    "ゔぁ": "va", "ゔぃ": "vi", "ゔぇ": "ve", "ゔぉ": "vo",
}

_JA_HIRAGANA_MONO: dict[str, str] = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo", "ゃ": "ya", "ゅ": "yu", "ょ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "ゐ": "i", "ゑ": "e", "を": "wo", "ん": "n",
    "っ": "cl", "ゔ": "vu",
}

_JA_TRAILING_VOWEL = {"a": "a", "i": "i", "u": "u", "e": "e", "o": "o"}
_JA_ROMAJI_KUNREI_ALIAS = {"si": "shi", "ti": "chi", "tu": "tsu", "hu": "fu", "zi": "ji", "di": "ji", "du": "zu", "sya": "sha", "syu": "shu", "syo": "sho", "tya": "cha", "tyu": "chu", "tyo": "cho", "zya": "ja", "zyu": "ju", "zyo": "jo"}
_JA_ROMAJI_KEYS = sorted(
    set(JA_MORA_PHONEMES) | set(_JA_ROMAJI_KUNREI_ALIAS) | {"ti", "di", "tu", "du", "wo"},
    key=len,
    reverse=True,
)


def _katakana_to_hiragana(text: str) -> str:
    chars: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F4:
            chars.append(chr(code - 0x60))
        elif ch == "ヴ":
            chars.append("ゔ")
        else:
            chars.append(ch)
    return "".join(chars)


_JA_MACRON_VOWELS = {
    "ā": "aa", "ī": "ii", "ū": "uu", "ē": "ee", "ō": "oo",
    "â": "aa", "î": "ii", "û": "uu", "ê": "ee", "ô": "oo",
}


def _tokenize_japanese_romaji_word(word: str) -> list[str]:
    moras: list[str] = []
    idx = 0
    length = len(word)
    while idx < length:
        if word.startswith("tch", idx):
            moras.append("cl")
            idx += 1
            continue
        if (
            idx + 1 < length
            and word[idx] == word[idx + 1]
            and word[idx] in "bcdfghjklmpqrstvwxz"
        ):
            moras.append("cl")
            idx += 1
            continue
        if word[idx] == "n":
            nxt = word[idx + 1] if idx + 1 < length else ""
            if not nxt or (nxt not in "aeiouy" and nxt != "'"):
                moras.append("n")
                idx += 1
                continue
            if nxt == "'":
                moras.append("n")
                idx += 2
                continue
        matched = None
        for key in _JA_ROMAJI_KEYS:
            if key in {"n", "cl"}:
                continue
            if word.startswith(key, idx):
                matched = _JA_ROMAJI_KUNREI_ALIAS.get(key, key)
                break
        if matched is None:
            raise PhonemeError(f"unsupported Japanese lyric segment '{word}'")
        moras.append(matched)
        idx += len(key)
    return moras


def japanese_moras(text: str) -> list[str]:
    """Convert pure Hiragana/Katakana/Romaji Japanese lyrics into normalized romaji morae."""
    raw = str(text or "").strip()
    if not raw:
        raise PhonemeError("empty Japanese lyric")
    raw_hira = _katakana_to_hiragana(raw)
    raw_stripped = re.sub(r"[\s，。！？、,.!?・「」『』〜~']+", "", raw_hira)
    trailing_particle: str | None = None
    if len(raw_stripped) >= 2 and raw_stripped[-1] == "へ" and (
        _is_cjk(raw_stripped[-2]) or ("\u3041" <= raw_stripped[-2] <= "\u3096")
    ):
        trailing_particle = "e"
        raw_hira = re.sub(r"へ([\s，。！？、,.!?・「」『』〜~']*)$", r"\1", raw_hira, count=1)
    elif len(raw_stripped) >= 2 and raw_stripped[-1] == "は" and _is_cjk(raw_stripped[-2]):
        trailing_particle = "wa"
        raw_hira = re.sub(r"は([\s，。！？、,.!?・「」『』〜~']*)$", r"\1", raw_hira, count=1)
    cleaned = unicodedata.normalize("NFC", convert_japanese_kanji_to_hiragana(raw_hira))
    stripped_core = re.sub(r"[\s，。！？、,.!?・「」『』〜~']+", "", cleaned)
    if trailing_particle is None and stripped_core == "は":
        return ["wa"]
    if trailing_particle is None and stripped_core == "へ":
        return ["e"]
    moras: list[str] = []
    romaji_buf: list[str] = []

    def _flush_romaji() -> None:
        if not romaji_buf:
            return
        word = "".join(romaji_buf).lower()
        romaji_buf.clear()
        moras.extend(_tokenize_japanese_romaji_word(word))

    idx = 0
    while idx < len(cleaned):
        ch = cleaned[idx]
        if ch.isspace() or ch in "，。！？、,.!?・「」『』〜~'":
            _flush_romaji()
            idx += 1
            continue
        if ch.lower() in _JA_MACRON_VOWELS:
            romaji_buf.append(_JA_MACRON_VOWELS[ch.lower()])
            idx += 1
            continue
        if "a" <= ch.lower() <= "z":
            romaji_buf.append(ch)
            idx += 1
            continue
        _flush_romaji()
        if ch == "ー":
            last_vowel = ""
            for prev in reversed(moras):
                if prev in {"cl", "n"}:
                    continue
                if prev and prev[-1] in _JA_TRAILING_VOWEL:
                    last_vowel = prev[-1]
                    break
            if not last_vowel:
                raise PhonemeError(f"Japanese prolonged sound mark 'ー' has no preceding vowel in '{text}'")
            moras.append(last_vowel)
            idx += 1
            continue
        pair = cleaned[idx:idx + 2]
        if pair in _JA_HIRAGANA_DIGRAPHS:
            moras.append(_JA_HIRAGANA_DIGRAPHS[pair])
            idx += 2
            continue
        if ch in _JA_HIRAGANA_MONO:
            moras.append(_JA_HIRAGANA_MONO[ch])
            idx += 1
            continue
        if _is_cjk(ch):
            raise PhonemeError(f"Japanese kanji '{ch}' requires hiragana, katakana, or romaji spelling")
        raise PhonemeError(f"unsupported Japanese lyric character '{ch}' in '{text}'")
    _flush_romaji()
    if trailing_particle is not None:
        moras.append(trailing_particle)
    if not moras:
        raise PhonemeError("empty Japanese lyric")
    return moras


def japanese_tokens(text: str) -> list[PhonemeToken]:
    """Tokenize pure Hiragana, Katakana, or Romaji Japanese lyrics into phoneme tokens."""
    moras = japanese_moras(text)
    symbols: list[str] = []
    for mora in moras:
        if mora in JA_MORA_PHONEMES:
            symbols.extend(JA_MORA_PHONEMES[mora])
        elif mora == "wo":
            symbols.append("o")
        else:
            raise PhonemeError(f"unsupported Japanese mora '{mora}'")
    return [PhonemeToken(symbol=s, is_vowel=_is_vowel(s)) for s in symbols]


YUE_ONSETS = {
    "b": "p", "p": "pʰ", "m": "m", "f": "f",
    "d": "t", "t": "tʰ", "n": "n", "l": "l",
    "g": "k", "k": "kʰ", "ng": "ŋ", "h": "h",
    "gw": "kw", "kw": "kʰw", "w": "w",
    "z": "ts", "c": "tsʰ", "s": "s", "j": "j",
}
YUE_NUCLEI = {
    "aa": "aː", "a": "ɐ", "e": "ɛː", "i": "iː", "o": "ɔː", "u": "uː",
    "oe": "œː", "eo": "ɵ", "yu": "yː", "m": "m̩", "ng": "ŋ̩",
}
YUE_CODAS = {
    "i": "i", "u": "u", "m": "m", "n": "n", "ng": "ŋ",
    "p": "p̚", "t": "t̚", "k": "k̚",
}


def cantonese_jyutping_syllables(text: str) -> list[str]:
    """Return validated tone-bearing Jyutping syllables for Cantonese Han lyrics."""
    try:
        import pycantonese  # type: ignore
    except ImportError as exc:
        raise PhonemeError("Cantonese lyrics require the pycantonese package") from exc
    syllables: list[str] = []
    for char in text:
        if char.isspace() or char in "，。！？、,.!?":
            continue
        if not _is_cjk(char):
            raise PhonemeError(f"Cantonese lyrics contain unsupported character '{char}'")
        entries = pycantonese.characters_to_jyutping(char)
        if not entries or not entries[0][1]:
            raise PhonemeError(f"no Cantonese Jyutping pronunciation found for '{char}'")
        # Querying one character at a time avoids multiword grouping ambiguity. The
        # lexicon can still choose context-independent heteronym readings; unknown or
        # pronunciationless characters remain loud errors rather than placeholders.
        syllable = str(entries[0][1]).strip().split()[0]
        if not syllable or not syllable[-1].isdigit():
            raise PhonemeError(f"invalid tone-bearing Jyutping pronunciation for '{char}'")
        syllables.append(syllable)
    if not syllables:
        raise PhonemeError(f"no Cantonese phonemes could be derived from '{text}'")
    return syllables


def cantonese_tokens(text: str) -> list[PhonemeToken]:
    """Decompose validated Jyutping syllables into explicit Cantonese phoneme tokens."""
    try:
        import pycantonese  # type: ignore
    except ImportError as exc:
        raise PhonemeError("Cantonese lyrics require the pycantonese package") from exc
    tokens: list[PhonemeToken] = []
    for syllable in cantonese_jyutping_syllables(text):
        parsed = pycantonese.parse_jyutping(syllable)
        if not parsed:
            raise PhonemeError(f"invalid Cantonese Jyutping syllable '{syllable}'")
        unit = parsed[0]
        if unit.onset:
            if unit.onset not in YUE_ONSETS:
                raise PhonemeError(f"unsupported Cantonese onset '{unit.onset}' in '{syllable}'")
            tokens.append(PhonemeToken(YUE_ONSETS[unit.onset], is_vowel=False))
        if unit.nucleus not in YUE_NUCLEI:
            raise PhonemeError(f"unsupported Cantonese nucleus '{unit.nucleus}' in '{syllable}'")
        tokens.append(PhonemeToken(YUE_NUCLEI[unit.nucleus], is_vowel=True))
        if unit.coda:
            if unit.coda not in YUE_CODAS:
                raise PhonemeError(f"unsupported Cantonese coda '{unit.coda}' in '{syllable}'")
            tokens.append(PhonemeToken(YUE_CODAS[unit.coda], is_vowel=False))
    return tokens


def mixed_mandarin_english_tokens(text: str) -> list[PhonemeToken]:
    """Tokenize one lyric containing Mandarin Han characters and/or English words.

    Cantonese shares Han orthography with Mandarin, so automatic mixed mode is
    deliberately limited to Mandarin+English rather than pretending it can detect
    Cantonese from text alone.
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
    tokens: list[PhonemeToken] = []
    for piece in pieces:
        if _is_cjk(piece[0]):
            tokens.extend(mandarin_tokens(piece))
        else:
            tokens.extend(english_tokens(piece))
    if not tokens:
        raise PhonemeError(f"no mixed-language phonemes could be derived from '{text}'")
    return tokens


def mixed_cantonese_english_tokens(text: str) -> list[PhonemeToken]:
    """Tokenize explicit Cantonese Han units mixed with English words."""
    normalized = fold_latin_lyric_text(text)
    pieces = re.findall(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}", normalized)
    if not pieces:
        if re.search(r"[\u3040-\u30ff]", normalized):
            raise PhonemeError("Japanese script is not supported in mixed Cantonese/English mode")
        raise PhonemeError(f"no Cantonese or English lyric units found in '{text}'")
    remainder = re.sub(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}|[\s，。！？、,.!?]+", "", normalized)
    if remainder:
        raise PhonemeError(f"mixed Cantonese/English lyrics contain unsupported character '{remainder[0]}'")
    tokens: list[PhonemeToken] = []
    for piece in pieces:
        tokens.extend(cantonese_tokens(piece) if _is_cjk(piece[0]) else english_tokens(piece))
    return tokens


def phonemes_for_text(text: str, language: str) -> list[PhonemeToken]:
    language = language.lower()
    if not text.strip():
        raise PhonemeError("lyric is empty; BDF Studio never silently substitutes 'la'")
    if language in {"mixed", "multilingual", "zh-en", "en-zh"}:
        return mixed_mandarin_english_tokens(text)
    if language in {"mixed-yue", "yue-en", "en-yue", "cantonese-english"}:
        return mixed_cantonese_english_tokens(text)
    if language in {"zh", "zh-cn", "mandarin", "cmn"}:
        return mandarin_tokens(text)
    if language in {"en", "en-us", "en-gb", "english"}:
        return english_tokens(text)
    if language in {"ja", "jp", "japanese"}:
        return japanese_tokens(text)
    if language in {"yue", "cantonese", "zh-hk"}:
        return cantonese_tokens(text)
    raise PhonemeError(f"unsupported lyric language: {language}")


_VALID_PHONEME_PREFIXES = frozenset({"zh", "en", "ja", "yue"})


def tokens_from_symbols(symbols: list[str]) -> list[PhonemeToken]:
    """Build validated manual phoneme tokens from user-supplied symbols."""
    cleaned = [symbol.strip() for symbol in symbols if symbol.strip()]
    if not cleaned:
        raise PhonemeError("manual phoneme override is empty")
    if any(symbol.lower() == "la" for symbol in cleaned):
        raise PhonemeError("placeholder phoneme 'la' is forbidden")
    for symbol in cleaned:
        if "_" in symbol:
            prefix, rest = symbol.split("_", 1)
            if prefix.lower() not in _VALID_PHONEME_PREFIXES or not rest or "_" in rest:
                raise PhonemeError(f"unsupported phoneme symbol: {symbol!r}")
    tokens = [PhonemeToken(symbol=symbol, is_vowel=_is_vowel(symbol)) for symbol in cleaned]
    if not any(token.is_vowel for token in tokens):
        raise PhonemeError("manual phoneme override has no vowel phoneme")
    return tokens


def timed_phonemes(tokens: list[PhonemeToken], duration_ms: float) -> list[Phoneme]:
    """Place a phoneme sequence relative to a beat-anchored first vowel.

    Only pre-vowel consonants receive negative onset times. Post-vowel consonants
    remain after the vowel instead of being incorrectly pulled before the beat.
    """
    vowel_indexes = [index for index, token in enumerate(tokens) if token.is_vowel]
    if not vowel_indexes:
        raise PhonemeError("lyric contains no vowel phoneme")
    first_vowel = vowel_indexes[0]
    pre_tokens = tokens[:first_vowel]
    post_tokens = tokens[first_vowel:]
    raw_duration_ms = float(duration_ms)
    degenerate_zero = (not math.isfinite(raw_duration_ms)) or raw_duration_ms <= 0.0
    duration_ms = 1.0 if degenerate_zero else raw_duration_ms
    phonemes: list[Phoneme] = []
    if degenerate_zero:
        pre_span = min(0.5, 0.25 * len(pre_tokens)) if pre_tokens else 0.0
        step = pre_span / max(1, len(pre_tokens))
        cursor = 0.0
        for token in pre_tokens:
            phonemes.append(Phoneme(symbol=token.symbol, start_ms=cursor, duration_ms=step, is_vowel=False))
            cursor += step
        vowel_anchor = cursor
    else:
        pre_ms = min(90.0, max(40.0, 45.0 + 7.5 * max(0, len(pre_tokens) - 1))) if pre_tokens else 0.0
        if pre_tokens and duration_ms < 40.0:
            pre_ms = min(pre_ms, duration_ms * 0.5)
        step = pre_ms / max(1, len(pre_tokens))
        cursor = -pre_ms
        for token in pre_tokens:
            phonemes.append(Phoneme(symbol=token.symbol, start_ms=cursor, duration_ms=step, is_vowel=False))
            cursor += step
        vowel_anchor = 0.0
    post_consonants = [token for token in post_tokens if not token.is_vowel]
    post_vowels = [token for token in post_tokens if token.is_vowel]
    coda_each = min(70.0, max(35.0, duration_ms * 0.08))
    coda_total = coda_each * len(post_consonants)
    max_coda_total = duration_ms * 0.35
    if coda_total > max_coda_total and post_consonants:
        coda_each = max_coda_total / len(post_consonants)
        coda_total = max_coda_total
    vowel_total = duration_ms - coda_total
    vowel_each = vowel_total / len(post_vowels)
    cursor = vowel_anchor
    for token in post_tokens:
        length = vowel_each if token.is_vowel else coda_each
        phonemes.append(Phoneme(symbol=token.symbol, start_ms=cursor, duration_ms=length, is_vowel=token.is_vowel))
        cursor += length
    validate_phoneme_inventory(phonemes)
    validate_phoneme_timing(phonemes)
    return phonemes


def build_timed_phonemes_from_symbols(
    symbols: list[str],
    duration_ms: float,
    *,
    offsets_ms: list[float | None] | None = None,
    locked_flags: list[bool] | None = None,
) -> list[Phoneme]:
    """Build positive-duration Phoneme models from imported USTX/SVP phoneme symbols."""
    cleaned = [str(symbol or "").strip() for symbol in symbols]
    valid_indices = [idx for idx, sym in enumerate(cleaned) if sym]
    if not valid_indices:
        return []
    syms = [cleaned[idx] for idx in valid_indices]
    if any(sym.lower() == "la" for sym in syms):
        raise PhonemeError("placeholder phoneme 'la' is forbidden")
    note_ms = max(20.0, float(duration_ms)) if math.isfinite(float(duration_ms)) else 250.0
    raw_offsets = (
        [offsets_ms[idx] if idx < len(offsets_ms) else None for idx in valid_indices]
        if offsets_ms is not None
        else [None] * len(syms)
    )
    raw_locked = (
        [bool(locked_flags[idx]) if idx < len(locked_flags) else (raw_offsets[k] is not None) for k, idx in enumerate(valid_indices)]
        if locked_flags is not None
        else [offset is not None for offset in raw_offsets]
    )
    vowels = [_is_vowel(sym) for sym in syms]

    if all(offset is None for offset in raw_offsets):
        if any(vowels) and not any(sym.lower() == "la" for sym in syms):
            tokens = [PhonemeToken(symbol=sym, is_vowel=is_v) for sym, is_v in zip(syms, vowels, strict=False)]
            built = timed_phonemes(tokens, note_ms)
            for phoneme, locked in zip(built, raw_locked, strict=False):
                phoneme.locked = bool(locked)
            return built
        each = round(max(5.0, note_ms / len(syms)), 2)
        return [
            Phoneme(
                symbol=sym,
                start_ms=round(idx * each, 2),
                duration_ms=each,
                is_vowel=vowels[idx],
                locked=raw_locked[idx],
            )
            for idx, sym in enumerate(syms)
        ]

    prev_explicit: float | None = None
    for offset in raw_offsets:
        if offset is None:
            continue
        val = float(offset)
        if not math.isfinite(val):
            raise PhonemeError("explicit phoneme offsets must be finite")
        if prev_explicit is not None and val < prev_explicit:
            raise PhonemeError("explicit phoneme offsets must be monotonically non-decreasing")
        if val >= note_ms:
            raise PhonemeError(f"explicit phoneme offset {val}ms exceeds note duration {note_ms}ms")
        prev_explicit = val

    first_vowel = next((idx for idx, is_v in enumerate(vowels) if is_v), None)
    starts: list[float] = []
    n = len(syms)
    for idx in range(n):
        explicit = raw_offsets[idx]
        prev = starts[-1] if starts else None
        if explicit is not None and math.isfinite(float(explicit)):
            val = float(explicit)
            if prev is not None and val < prev + 5.0:
                val = prev + 5.0
            starts.append(val)
            continue
        next_idx = next((j for j in range(idx + 1, n) if raw_offsets[j] is not None and math.isfinite(float(raw_offsets[j]))), None)
        next_val = float(raw_offsets[next_idx]) if next_idx is not None else None
        if idx == first_vowel and (prev is None or prev <= -5.0) and (next_val is None or next_val >= 5.0):
            starts.append(0.0)
        elif prev is None:
            if first_vowel is not None and idx < first_vowel and (next_val is None or next_val >= -15.0):
                starts.append(-45.0)
            else:
                starts.append(0.0)
        elif next_idx is not None and next_val is not None:
            span = max(5.0 * (next_idx - idx + 1), next_val - prev)
            starts.append(prev + span / (next_idx - idx + 1))
        else:
            remaining_end = max(prev + 20.0 * (n - idx), note_ms)
            step = max(5.0, (remaining_end - prev) / (n - idx + 1))
            starts.append(prev + step)

    phonemes_out: list[Phoneme] = []
    for idx, sym in enumerate(syms):
        if idx + 1 < n:
            dur = round(max(5.0, starts[idx + 1] - starts[idx]), 2)
        else:
            dur = round(max(20.0, note_ms - starts[idx]), 2)
        phonemes_out.append(
            Phoneme(
                symbol=sym,
                start_ms=round(starts[idx], 2),
                duration_ms=dur,
                is_vowel=vowels[idx],
                locked=raw_locked[idx],
            )
        )
    validate_phoneme_inventory(phonemes_out)
    validate_phoneme_timing(phonemes_out, require_beat_anchor=False)
    return phonemes_out


def ensure_note_phonemes(
    note: Note,
    language: str,
    duration_ms: float | None = None,
    *,
    require_beat_anchor: bool = True,
) -> list[Phoneme]:
    """Populate or validate strict phonemes for a note.

    Note onset is defined as the first vowel onset. Pre-vowel consonants receive
    negative offsets while post-vowel consonants remain in sequence after the vowel.
    """
    if note.phonemes:
        if not any(p.is_vowel for p in note.phonemes):
            # Projects saved before phoneme vowel metadata was persisted reload with
            # every flag at the pydantic default false. Reclassify those symbols
            # against the acoustic inventory instead of bricking unrelated edits;
            # a genuinely consonant-only manual override still fails below.
            for phoneme in note.phonemes:
                if _is_vowel(phoneme.symbol):
                    phoneme.is_vowel = True
        if require_beat_anchor and not any(p.is_vowel for p in note.phonemes):
            raise PhonemeError(f"note '{note.lyric}' has no vowel phoneme")
        validate_phoneme_inventory(note.phonemes)
        validate_phoneme_timing(note.phonemes, require_beat_anchor=require_beat_anchor)
        return note.phonemes
    tokens = phonemes_for_text(note.lyric, language)
    if duration_ms is None:
        # Nominal 120 BPM fallback for CLI/model-unit use; server/render callers pass
        # the exact project-tempo duration whenever available.
        duration_ms = note.duration_ticks * 60000.0 / (120.0 * 480.0)
    note.phonemes = timed_phonemes(tokens, duration_ms)
    return note.phonemes


_ORDERED_REST_LYRICS = frozenset({"", "_", "sp", "ap", "sil", "pau", "br", "r"})


def ensure_ordered_note_phonemes(
    notes: list[Note],
    language,
    duration_ms_for_note,
    *,
    require_beat_anchor: bool = True,
) -> None:
    """Validate a monophonic note sequence, deriving melisma continuations truthfully.

    A '-' continuation has no new onset or coda. It sustains the final vowel of the
    nearest preceding sung lyric and is invalid before any sung lyric.
    """
    ordered = sorted(notes, key=lambda note: (note.start_ticks, note.pitch, note.id))
    language_for_note = language if callable(language) else lambda _note: language
    sustained_vowel: str | None = None
    for note in ordered:
        lyric = note.lyric.strip()
        if lyric.lower() in _ORDERED_REST_LYRICS:
            sustained_vowel = None
            continue
        if lyric in {"-", "+"} and not note.phonemes:
            if sustained_vowel is None:
                raise PhonemeError(f"melisma continuation '{lyric}' cannot appear before a sung lyric note")
            note.phonemes = timed_phonemes([PhonemeToken(symbol=sustained_vowel, is_vowel=True)], duration_ms_for_note(note))
        elif lyric:
            ensure_note_phonemes(
                note,
                language_for_note(note),
                duration_ms_for_note(note),
                require_beat_anchor=require_beat_anchor,
            )
        vowels = [phoneme for phoneme in note.phonemes if phoneme.is_vowel]
        if vowels:
            sustained_vowel = vowels[-1].symbol


def validate_phoneme_timing(phonemes, *, require_beat_anchor: bool = True) -> None:
    """Require contiguous, positive, beat-anchored manual timing (or flexible DiffSinger timing)."""
    if not phonemes:
        return
    if not require_beat_anchor:
        if all(float(p.duration_ms) == 0.0 for p in phonemes):
            return
        for p in phonemes:
            if (
                not math.isfinite(float(p.start_ms))
                or not math.isfinite(float(p.duration_ms))
                or float(p.duration_ms) <= 0.0
            ):
                raise PhonemeError("phoneme durations must be finite and positive")
        for left, right in zip(phonemes, phonemes[1:], strict=False):
            if float(right.start_ms) < float(left.start_ms) - 1.0:
                raise PhonemeError("phoneme start times must be monotonically non-decreasing")
        return
    for p in phonemes:
        if not math.isfinite(float(p.start_ms)):
            raise PhonemeError("phoneme start times must be finite")
        if not math.isfinite(float(p.duration_ms)) or float(p.duration_ms) <= 0.0:
            raise PhonemeError("phoneme durations must be finite and positive")
    first_vowel = next((p for p in phonemes if p.is_vowel), None)
    if first_vowel is None:
        raise PhonemeError("phoneme inventory has no vowel phoneme")
    if abs(first_vowel.start_ms) > 0.75:
        raise PhonemeError("first vowel must start at 0ms to preserve the beat anchor")
    for left, right in zip(phonemes, phonemes[1:], strict=False):
        if left.duration_ms <= 0 or right.duration_ms <= 0:
            raise PhonemeError("phoneme durations must be positive")
        boundary = left.start_ms + left.duration_ms
        if abs(boundary - right.start_ms) > 0.75:
            raise PhonemeError("phonemes must be contiguous without gaps or overlaps")


def validate_phoneme_inventory(phonemes) -> None:
    # A legitimate isolated phoneme can be 'a'; only reject a one-symbol all-vowel
    # inventory when it was supplied as the literal text placeholder "la".
    literal_placeholders = [p.symbol for p in phonemes if p.symbol.lower() == "la"]
    if literal_placeholders:
        raise PhonemeError("placeholder phoneme 'la' is forbidden")
    if any(not p.symbol.strip() for p in phonemes):
        raise PhonemeError("empty phoneme symbol")
