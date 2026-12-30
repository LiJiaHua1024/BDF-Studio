"""OpenUtau DiffSinger phoneme/G2P/language-id resolver for BDF Studio vocal scores."""
from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pypinyin import Style, lazy_pinyin

from bdf_studio.core.diffsinger_library import DiffSingerVoicebank
from bdf_studio.core.models import Note
from bdf_studio.core.phonemes import (
    _ENGLISH_WORD_PATTERN,
    PhonemeError,
    cantonese_jyutping_syllables,
    english_tokens,
    fold_latin_lyric_text,
    japanese_moras,
    phonemes_for_text,
)

_RESOURCES_LOCK = threading.RLock()
_MAX_RESOURCES_CACHE = 32
_RESOURCES_CACHE: OrderedDict[tuple[Any, ...], DsPhonemeResources] = OrderedDict()

_IPA_TO_ARPABET: dict[str, tuple[str, ...]] = {
    "i": ("iy",),
    "u": ("uw",),
    "ə": ("ah",),
    "ən": ("ah", "n"),
    "aɪ": ("ay",),
    "aʊ": ("aw",),
    "ɔɪ": ("oy",),
    "eɪ": ("ey",),
    "oʊ": ("ow",),
    "ɝ": ("er",),
    "ɚ": ("er",),
    "ʌ": ("ah",),
    "ɔ": ("ao",),
    "ɑ": ("aa",),
    "ɪ": ("ih",),
    "ɛ": ("eh",),
    "æ": ("ae",),
    "ʊ": ("uh",),
    "ð": ("dh",),
    "θ": ("th",),
    "ʃ": ("sh",),
    "ʒ": ("zh",),
    "tʃ": ("ch",),
    "dʒ": ("jh",),
    "ŋ": ("ng",),
    "j": ("y",),
    "h": ("hh",),
    "ɹ": ("r",),
    "ɾ": ("dx",),
    "ʔ": ("q",),
    "ks": ("k", "s"),
}


@lru_cache(maxsize=1)
def _get_cmudict() -> dict[str, list[list[str]]]:
    try:
        import cmudict  # type: ignore

        loaded = cmudict.dict()
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}

# Romaji onset/vowel split to OpenUtau DiffSinger Japanese symbols when dictionary omits a mora
_JA_MORA_FALLBACK: dict[str, list[str]] = {
    "a": ["a"], "i": ["i"], "u": ["u"], "e": ["e"], "o": ["o"], "n": ["N"], "cl": ["cl"],
    "ka": ["k", "a"], "ki": ["k", "i"], "ku": ["k", "u"], "ke": ["k", "e"], "ko": ["k", "o"],
    "ga": ["g", "a"], "gi": ["g", "i"], "gu": ["g", "u"], "ge": ["g", "e"], "go": ["g", "o"],
    "sa": ["s", "a"], "shi": ["sh", "i"], "su": ["s", "u"], "se": ["s", "e"], "so": ["s", "o"],
    "za": ["z", "a"], "ji": ["j", "i"], "zu": ["z", "u"], "ze": ["z", "e"], "zo": ["z", "o"],
    "ta": ["t", "a"], "chi": ["ch", "i"], "tsu": ["ts", "u"], "te": ["t", "e"], "to": ["t", "o"],
    "tsa": ["ts", "a"], "tsi": ["ts", "i"], "tse": ["ts", "e"], "tso": ["ts", "o"],
    "da": ["d", "a"], "di": ["d", "i"], "du": ["d", "u"], "de": ["d", "e"], "do": ["d", "o"],
    "na": ["n", "a"], "ni": ["n", "i"], "nu": ["n", "u"], "ne": ["n", "e"], "no": ["n", "o"],
    "ha": ["h", "a"], "hi": ["h", "i"], "fu": ["f", "u"], "he": ["h", "e"], "ho": ["h", "o"],
    "ba": ["b", "a"], "bi": ["b", "i"], "bu": ["b", "u"], "be": ["b", "e"], "bo": ["b", "o"],
    "pa": ["p", "a"], "pi": ["p", "i"], "pu": ["p", "u"], "pe": ["p", "e"], "po": ["p", "o"],
    "ma": ["m", "a"], "mi": ["m", "i"], "mu": ["m", "u"], "me": ["m", "e"], "mo": ["m", "o"],
    "ya": ["y", "a"], "yu": ["y", "u"], "yo": ["y", "o"],
    "ra": ["r", "a"], "ri": ["r", "i"], "ru": ["r", "u"], "re": ["r", "e"], "ro": ["r", "o"],
    "wa": ["w", "a"], "wi": ["w", "i"], "we": ["w", "e"], "wo": ["w", "o"], "wao": ["w", "a", "o"],
    "va": ["v", "a"], "vi": ["v", "i"], "vu": ["v", "u"], "ve": ["v", "e"], "vo": ["v", "o"],
    "fa": ["f", "a"], "fi": ["f", "i"], "fe": ["f", "e"], "fo": ["f", "o"],
    "ti": ["t", "i"], "tu": ["t", "u"],
    "kya": ["ky", "a"], "kyu": ["ky", "u"], "kyo": ["ky", "o"],
    "gya": ["gy", "a"], "gyu": ["gy", "u"], "gyo": ["gy", "o"],
    "sha": ["sh", "a"], "shu": ["sh", "u"], "sho": ["sh", "o"], "she": ["sh", "e"],
    "ja": ["j", "a"], "ju": ["j", "u"], "jo": ["j", "o"], "je": ["j", "e"],
    "cha": ["ch", "a"], "chu": ["ch", "u"], "cho": ["ch", "o"], "che": ["ch", "e"],
    "nya": ["ny", "a"], "nyu": ["ny", "u"], "nyo": ["ny", "o"],
    "hya": ["hy", "a"], "hyu": ["hy", "u"], "hyo": ["hy", "o"],
    "bya": ["by", "a"], "byu": ["by", "u"], "byo": ["by", "o"],
    "pya": ["py", "a"], "pyu": ["py", "u"], "pyo": ["py", "o"],
    "mya": ["my", "a"], "myu": ["my", "u"], "myo": ["my", "o"],
    "rya": ["ry", "a"], "ryu": ["ry", "u"], "ryo": ["ry", "o"],
    "dya": ["dy", "a"], "dyu": ["dy", "u"], "dyo": ["dy", "o"],
}

_ARPABET_TO_DS_ZH_VOWEL_HINT = {"SP", "AP", "a", "o", "e", "i", "u", "v", "ai", "ei", "ao", "ou", "ia", "iE", "io", "ua", "ue", "uE", "uo", "vE", "er", "iz", "ir", "aa", "ae", "ah", "aw", "ax", "ay", "eh", "ey", "ih", "iy", "ow", "oy", "uh", "uw"}


@dataclass
class ResolvedNotePhonemes:
    note_index: int
    note_id: str
    start_ms: float
    end_ms: float
    midi: int
    phonemes: list[str]
    is_vowel: list[bool]
    is_glide: list[bool]
    is_extension: bool = False
    is_rest: bool = False
    manual_durations_ms: list[float] | None = None
    manual_first_onset_ms: float | None = None
    manual_locked: bool = False


@dataclass
class DsPhonemeResources:
    phoneme_to_id: dict[str, int]
    language_to_id: dict[str, int]
    symbol_types: dict[str, str] = field(default_factory=dict)
    entries_by_lang: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    replacements_by_lang: dict[str, dict[str, str]] = field(default_factory=dict)
    pending_dsdict_files: dict[str, list[Path]] = field(default_factory=dict, repr=False, compare=False)
    _loaded_langs: set[str] = field(default_factory=set, repr=False, compare=False)
    _load_lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    def ensure_language_loaded(self, lang_key: str) -> None:
        key = str(lang_key or "").strip().lower()
        if not key:
            return
        with self._load_lock:
            if key in self._loaded_langs:
                return
            for ds_path in self.pending_dsdict_files.get(key, ()):
                _merge_dsdict(self, key, ds_path)
            self._loaded_langs.add(key)

    def phoneme_language(self, symbol: str) -> str:
        if "/" in symbol:
            return symbol.split("/", 1)[0]
        return ""

    def language_id(self, symbol: str) -> int:
        lang = self.phoneme_language(symbol)
        if not lang:
            return 0
        return int(self.language_to_id.get(lang, 0))

    def is_vowel(self, symbol: str) -> bool:
        if symbol in {"SP", "AP"}:
            return True
        prefix = self.phoneme_language(symbol)
        if prefix:
            self.ensure_language_loaded(prefix)
        sym_type = self.symbol_types.get(symbol, "")
        if sym_type:
            return sym_type == "vowel"
        bare = symbol.split("/", 1)[-1].lower()
        if bare == "y" or (len(bare) == 2 and bare.endswith("y") and bare[0] not in "aeiou"):
            return False
        return bare in _ARPABET_TO_DS_ZH_VOWEL_HINT or any(ch in bare for ch in "aeiou")

    def is_glide(self, symbol: str) -> bool:
        prefix = self.phoneme_language(symbol)
        if prefix:
            self.ensure_language_loaded(prefix)
        sym_type = self.symbol_types.get(symbol, "")
        return sym_type in {"semivowel", "glide"}

    def normalize_symbol(self, symbol: str, lang_hint: str = "") -> str | None:
        s = symbol.strip()
        if not s:
            return None
        prefix = self.phoneme_language(s)
        if prefix:
            self.ensure_language_loaded(prefix)
        if lang_hint:
            self.ensure_language_loaded(lang_hint)
        if s in self.phoneme_to_id:
            return s
        reps = self.replacements_by_lang.get(lang_hint, {})
        if s in reps and reps[s] in self.phoneme_to_id:
            return reps[s]
        if lang_hint:
            prefixed = f"{lang_hint}/{s}"
            if prefixed in self.phoneme_to_id:
                return prefixed
            lowered = f"{lang_hint}/{s.lower()}"
            if lowered in self.phoneme_to_id:
                return lowered
        return None


def _read_text_utf8_sig(path: Path) -> str:
    return path.read_bytes().decode("utf-8-sig")


def _load_phonemes_table(path: Path) -> dict[str, int]:
    raw_text = _read_text_utf8_sig(path)
    if path.suffix.lower() == ".json":
        data = json.loads(raw_text)
        return {str(k): int(v) for k, v in data.items()}
    lines = raw_text.splitlines()
    return {line.strip(): idx for idx, line in enumerate(lines) if line.strip()}


_DEFAULT_EAGER_MAX_BYTES = 256 * 1024
_YAML_LOADER = getattr(yaml, "CBaseLoader", yaml.BaseLoader)


def _load_yaml_str_mode(path: Path) -> dict[str, Any]:
    # BaseLoader prevents PyYAML 1.1 from turning unquoted 'no'/'on' into booleans
    raw = _read_text_utf8_sig(path)
    loaded = yaml.load(raw, Loader=_YAML_LOADER)
    return dict(loaded) if isinstance(loaded, dict) else {}


def _parse_scalar_value(raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return ""
    if text[0] in "{[&*|!>%":
        return None
    if text[0] == "'":
        i = 1
        end = -1
        while i < len(text):
            if text[i] == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    i += 2
                    continue
                end = i
                break
            i += 1
        if end <= 0:
            return None
        tail = text[end + 1 :].strip()
        if tail and not tail.startswith("#"):
            return None
        return text[1:end].replace("''", "'")
    if text[0] == '"':
        i = 1
        end = -1
        while i < len(text):
            if text[i] == "\\":
                i += 2
                continue
            if text[i] == '"':
                end = i
                break
            i += 1
        if end <= 0:
            return None
        tail = text[end + 1 :].strip()
        if tail and not tail.startswith("#"):
            return None
        inner = text[1:end]
        if "\\" not in inner:
            return inner
        try:
            decoded = json.loads(text[: end + 1])
            return str(decoded)
        except ValueError:
            return None
    comment_idx = text.find(" #")
    if comment_idx >= 0:
        text = text[:comment_idx].strip()
    if text in {"null", "Null", "NULL", "~"}:
        return ""
    if any(ch in text for ch in ("{", "[", "&", "*")):
        return None
    return text


def _split_yaml_kv(text: str) -> tuple[str, str] | None:
    idx = text.find(":")
    if idx <= 0:
        return None
    key = text[:idx].strip().strip("'\"")
    rest = text[idx + 1 :].strip()
    if not key or not all(ch.isalnum() or ch in "_-" for ch in key):
        return None
    return key, rest


def _merge_dsdict_fast(resources: DsPhonemeResources, lang_key: str, dsdict_path: Path) -> bool:
    """Stream-parse standard OpenUtau block-YAML dsdict files with low memory overhead."""
    phoneme_to_id = resources.phoneme_to_id
    sym_types: dict[str, str] = {}
    new_entries: list[tuple[str, list[str]]] = []
    new_reps: list[tuple[str, str]] = []

    section: str | None = None
    cur_sym: str | None = None
    cur_type: str | None = None
    cur_grapheme: str | None = None
    cur_phones: list[str] | None = None
    in_phonemes = False
    entry_indent = -1
    phonemes_indent = -1
    cur_from: str | None = None
    cur_to: str | None = None

    def _flush_symbol() -> None:
        nonlocal cur_sym, cur_type
        if cur_sym and cur_type:
            sym_types.setdefault(cur_sym, cur_type.lower())
        cur_sym = None
        cur_type = None

    def _flush_entry() -> None:
        nonlocal cur_grapheme, cur_phones, in_phonemes, phonemes_indent
        if cur_grapheme and cur_phones:
            if all(p in phoneme_to_id for p in cur_phones):
                new_entries.append((cur_grapheme, cur_phones))
        cur_grapheme = None
        cur_phones = None
        in_phonemes = False
        phonemes_indent = -1

    def _flush_rep() -> None:
        nonlocal cur_from, cur_to
        if cur_from and cur_to:
            new_reps.append((cur_from, cur_to))
        cur_from = None
        cur_to = None

    def _flush_all() -> None:
        _flush_symbol()
        _flush_entry()
        _flush_rep()

    with dsdict_path.open("r", encoding="utf-8-sig", errors="strict") as handle:
        for raw_line in handle:
            line = raw_line.rstrip("\r\n")
            stripped = line.lstrip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(line) - len(stripped)
            if stripped.startswith(("---", "...", "%", "<<:")) or stripped[0] in "{[&*|!>":
                return False
            if stripped.startswith("- ") and stripped[2:].lstrip()[:1] in "{[&*|!>":
                return False

            if indent == 0 and not stripped.startswith("-"):
                kv = _split_yaml_kv(stripped)
                if kv is None:
                    return False
                top_key, top_rest = kv
                if top_rest and not top_rest.startswith("#"):
                    return False
                if top_key in {"symbols", "entries", "replacements"}:
                    _flush_all()
                    section = top_key
                    entry_indent = -1
                    continue
                return False

            if section is None:
                return False

            if section == "symbols":
                if stripped.startswith("- "):
                    _flush_symbol()
                    item_rest = stripped[2:].strip()
                    if not item_rest:
                        continue
                    kv = _split_yaml_kv(item_rest)
                    if kv is None:
                        return False
                    k, v = kv
                    val = _parse_scalar_value(v)
                    if val is None:
                        return False
                    if k == "symbol":
                        cur_sym = val
                    elif k == "type":
                        cur_type = val
                elif stripped == "-":
                    _flush_symbol()
                else:
                    kv = _split_yaml_kv(stripped)
                    if kv is None:
                        return False
                    k, v = kv
                    val = _parse_scalar_value(v)
                    if val is None:
                        return False
                    if k == "symbol":
                        cur_sym = val
                    elif k == "type":
                        cur_type = val
                continue

            if section == "entries":
                is_seq_item = stripped.startswith("- ") or stripped == "-"
                if is_seq_item:
                    item_rest = stripped[2:].strip() if stripped.startswith("- ") else ""
                    item_kv = _split_yaml_kv(item_rest) if item_rest else None
                    is_new_entry = (
                        entry_indent < 0
                        or indent <= entry_indent
                        or (item_kv is not None and item_kv[0] in {"grapheme", "phonemes"})
                    )
                    if is_new_entry and not (in_phonemes and indent > phonemes_indent):
                        _flush_entry()
                        if entry_indent < 0:
                            entry_indent = indent
                        if item_kv is not None:
                            k, v = item_kv
                            if k == "grapheme":
                                val = _parse_scalar_value(v)
                                if val is None:
                                    return False
                                cur_grapheme = val
                            elif k == "phonemes":
                                if v and not v.startswith("#"):
                                    return False
                                cur_phones = []
                                in_phonemes = True
                                phonemes_indent = indent
                            elif _parse_scalar_value(v) is None:
                                return False
                        continue
                    if in_phonemes:
                        if not item_rest or item_rest.startswith("#"):
                            continue
                        val = _parse_scalar_value(item_rest)
                        if val is None:
                            return False
                        if cur_phones is not None and val:
                            cur_phones.append(val)
                        continue
                    return False

                kv = _split_yaml_kv(stripped)
                if kv is None:
                    return False
                k, v = kv
                if k == "grapheme":
                    in_phonemes = False
                    val = _parse_scalar_value(v)
                    if val is None:
                        return False
                    cur_grapheme = val
                elif k == "phonemes":
                    if v and not v.startswith("#"):
                        return False
                    cur_phones = []
                    in_phonemes = True
                    phonemes_indent = indent
                else:
                    in_phonemes = False
                    if _parse_scalar_value(v) is None:
                        return False
                continue

            if section == "replacements":
                if stripped.startswith("- ") or stripped == "-":
                    _flush_rep()
                    item_rest = stripped[2:].strip() if stripped.startswith("- ") else ""
                    if not item_rest:
                        continue
                    kv = _split_yaml_kv(item_rest)
                    if kv is None:
                        return False
                    k, v = kv
                    val = _parse_scalar_value(v)
                    if val is None:
                        return False
                    if k == "from":
                        cur_from = val
                    elif k == "to":
                        cur_to = val
                else:
                    kv = _split_yaml_kv(stripped)
                    if kv is None:
                        return False
                    k, v = kv
                    val = _parse_scalar_value(v)
                    if val is None:
                        return False
                    if k == "from":
                        cur_from = val
                    elif k == "to":
                        cur_to = val
                continue

    _flush_all()
    for sym, stype in sym_types.items():
        resources.symbol_types.setdefault(sym, stype)
    entries = resources.entries_by_lang.setdefault(lang_key, {})
    for key, valid in new_entries:
        entries.setdefault(key, valid)
        entries.setdefault(key.lower(), valid)
    reps = resources.replacements_by_lang.setdefault(lang_key, {})
    for frm, to in new_reps:
        reps[frm] = to
    return True


def _merge_dsdict(resources: DsPhonemeResources, lang_key: str, dsdict_path: Path) -> None:
    if _merge_dsdict_fast(resources, lang_key, dsdict_path):
        return
    data = _load_yaml_str_mode(dsdict_path)
    for item in data.get("symbols") or []:
        if isinstance(item, dict):
            sym = str(item.get("symbol") or "").strip()
            stype = str(item.get("type") or "").strip().lower()
            if sym and stype:
                resources.symbol_types.setdefault(sym, stype)
    entries = resources.entries_by_lang.setdefault(lang_key, {})
    for item in data.get("entries") or []:
        if not isinstance(item, dict):
            continue
        grapheme = item.get("grapheme")
        if grapheme is None:
            continue
        key = str(grapheme).strip()
        if not key:
            continue
        raw_phones = [str(p).strip() for p in (item.get("phonemes") or []) if str(p).strip()]
        valid = [p for p in raw_phones if p in resources.phoneme_to_id]
        if len(valid) == len(raw_phones) and valid:
            entries.setdefault(key, valid)
            entries.setdefault(key.lower(), valid)
    reps = resources.replacements_by_lang.setdefault(lang_key, {})
    for item in data.get("replacements") or []:
        if isinstance(item, dict):
            frm = str(item.get("from") or "").strip()
            to = str(item.get("to") or "").strip()
            if frm and to:
                reps[frm] = to


def _file_stat_sig(path: Path) -> tuple[str, int, int]:
    try:
        rp = path.resolve()
        st = rp.stat()
        return (str(rp), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (str(path), -1, -1)


def load_voicebank_phoneme_resources(voicebank: DiffSingerVoicebank, phonemes_path_override: str = "") -> DsPhonemeResources:
    p_path = Path(phonemes_path_override) if phonemes_path_override else Path(voicebank.phonemes_path)
    resolved_p = p_path.resolve()
    phoneme_sig = _file_stat_sig(resolved_p)
    search_dirs = [Path(voicebank.config_dir), Path(voicebank.root_dir)]
    for sub in voicebank.module_configs.values():
        cfg_dir = sub.get("config_dir")
        if cfg_dir:
            search_dirs.append(Path(cfg_dir))
    dir_key = tuple(str(d.resolve()) if d.exists() else str(d) for d in search_dirs)

    lang_ref = str(voicebank.raw_config.get("languages") or "").strip()
    lang_candidates: list[Path] = []
    if lang_ref:
        for folder in search_dirs:
            cand = folder / lang_ref
            if cand.is_file():
                lang_candidates.append(cand)
    for folder in search_dirs:
        fallback = folder / "languages.json"
        if fallback.is_file() and fallback not in lang_candidates:
            lang_candidates.append(fallback)
    lang_sig = tuple(_file_stat_sig(c) for c in lang_candidates)

    pending: dict[str, list[Path]] = {}
    seen_files: set[Path] = set()
    dsdict_sigs: list[tuple[str, int, int]] = []
    for folder in search_dirs:
        if not folder.exists():
            continue
        for p in sorted(folder.glob("dsdict*.yaml")):
            rp = p.resolve()
            if rp in seen_files:
                continue
            seen_files.add(rp)
            dsdict_sigs.append(_file_stat_sig(rp))
            stem = p.stem.lower()
            lang_key = stem.split("dsdict-", 1)[1].strip() if stem.startswith("dsdict-") else "default"
            pending.setdefault(lang_key, []).append(p)
    dsdict_sig = tuple(sorted(dsdict_sigs))

    cache_key = (str(resolved_p), phoneme_sig, lang_sig, dsdict_sig, dir_key)

    with _RESOURCES_LOCK:
        cached = _RESOURCES_CACHE.get(cache_key)
        if cached is not None:
            _RESOURCES_CACHE.move_to_end(cache_key)
            return cached

    phoneme_to_id = _load_phonemes_table(resolved_p)
    lang_map: dict[str, int] = {}
    for cand in lang_candidates:
        try:
            loaded = json.loads(_read_text_utf8_sig(cand))
            if isinstance(loaded, dict):
                lang_map = {str(k).strip(): int(v) for k, v in loaded.items()}
                break
        except (OSError, UnicodeDecodeError, ValueError):
            continue

    resources = DsPhonemeResources(
        phoneme_to_id=phoneme_to_id,
        language_to_id=lang_map,
        pending_dsdict_files=pending,
    )
    resources.symbol_types["SP"] = "vowel"
    resources.symbol_types["AP"] = "vowel"
    has_specific_langs = any(k != "default" for k in pending)
    if not has_specific_langs:
        resources.ensure_language_loaded("default")
    else:
        deferred_default: list[Path] = []
        for p in pending.get("default", ()):
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            if size <= _DEFAULT_EAGER_MAX_BYTES:
                _merge_dsdict(resources, "default", p)
            else:
                deferred_default.append(p)
        if deferred_default:
            pending["default"] = deferred_default
        else:
            pending.pop("default", None)
            resources._loaded_langs.add("default")

    with _RESOURCES_LOCK:
        existing = _RESOURCES_CACHE.get(cache_key)
        if existing is not None:
            _RESOURCES_CACHE.move_to_end(cache_key)
            return existing
        stale_keys = [k for k in _RESOURCES_CACHE if k[0] == str(resolved_p) and k[-1] == dir_key]
        for stale in stale_keys:
            _RESOURCES_CACHE.pop(stale, None)
        _RESOURCES_CACHE[cache_key] = resources
        _RESOURCES_CACHE.move_to_end(cache_key)
        while len(_RESOURCES_CACHE) > _MAX_RESOURCES_CACHE:
            _RESOURCES_CACHE.popitem(last=False)
        return resources


def _resolve_mandarin_char(char: str, resources: DsPhonemeResources, *, pinyin_override: str | None = None) -> list[str]:
    resources.ensure_language_loaded("zh")
    entries = resources.entries_by_lang.get("zh") or {}
    if not entries:
        resources.ensure_language_loaded("default")
        entries = resources.entries_by_lang.get("default") or {}
    if not pinyin_override and char in entries:
        return list(entries[char])
    if pinyin_override:
        raw_syl = pinyin_override
    else:
        pinyin = lazy_pinyin(char, style=Style.NORMAL, errors=lambda _: [])
        if not pinyin or not pinyin[0]:
            raise PhonemeError(f"no Mandarin pronunciation found for '{char}' in DiffSinger")
        raw_syl = pinyin[0]
    syl = raw_syl.lower().replace("u:", "v").replace("ü", "v")
    if syl in entries:
        return list(entries[syl])
    if f"zh/{syl}" in entries:
        return list(entries[f"zh/{syl}"])
    # Fallback via pinyin initial/final split (never feed IPA p/t/k into pinyin zh/* table)
    zero_initial_finals = {
        "yi": "i", "yin": "in", "ying": "ing", "ya": "ia", "ye": "ie", "yao": "iao",
        "you": "iou", "yan": "ian", "yang": "iang", "yong": "iong",
        "yu": "v", "yue": "ve", "yuan": "van", "yun": "vn",
        "wu": "u", "wa": "ua", "wo": "uo", "wai": "uai", "wei": "uei",
        "wan": "uan", "wen": "uen", "wang": "uang", "weng": "ueng",
        "n": "en", "ng": "en", "hng": "en",
    }
    pinyin_initials = (
        "zh", "ch", "sh", "b", "p", "m", "f", "d", "t", "n", "l",
        "g", "k", "h", "j", "q", "x", "r", "z", "c", "s",
    )
    init = ""
    fin = syl
    if syl in zero_initial_finals:
        fin = zero_initial_finals[syl]
    else:
        for cand in pinyin_initials:
            if syl.startswith(cand) and len(syl) > len(cand):
                init = cand
                fin = syl[len(cand):]
                break
    # Canonicalize Mandarin pinyin finals to OpenVPI DiffSinger conventions
    if init in {"j", "q", "x"} and fin.startswith("u"):
        fin = "v" + fin[1:]
    if fin in {"ue", "ve", "yue"}:
        fin = "ve"
    elif init in {"zh", "ch", "sh", "r"} and fin == "i":
        fin = "ir"
    elif init in {"z", "c", "s"} and fin == "i":
        fin = "i0"
    parts = [p for p in (init, fin) if p]
    resolved: list[str] = []
    all_mapped = True
    for part in parts:
        norm = resources.normalize_symbol(part, "zh") or resources.normalize_symbol(part, "")
        if norm is None:
            all_mapped = False
            break
        resolved.append(norm)
    if all_mapped and resolved:
        return resolved
    raise PhonemeError(f"mandarin syllable '{syl}' is unsupported by DiffSinger voicebank")


def _resolve_japanese_text(text: str, resources: DsPhonemeResources) -> list[str]:
    resources.ensure_language_loaded("ja")
    entries = resources.entries_by_lang.get("ja") or {}
    if not entries:
        resources.ensure_language_loaded("default")
        entries = resources.entries_by_lang.get("default") or {}
    cleaned = text.strip()
    if cleaned in entries:
        return list(entries[cleaned])
    moras = japanese_moras(cleaned)
    out: list[str] = []
    for mora in moras:
        if mora in entries:
            out.extend(entries[mora])
            continue
        if mora in _JA_MORA_FALLBACK:
            mapped: list[str] = []
            ok = True
            for sym in _JA_MORA_FALLBACK[mora]:
                norm = resources.normalize_symbol(sym, "ja") or resources.normalize_symbol(sym, "")
                if not norm:
                    ok = False
                    break
                mapped.append(norm)
            if ok and mapped:
                out.extend(mapped)
                continue
        raise PhonemeError(f"Japanese mora '{mora}' is unsupported by DiffSinger voicebank")
    return out


def _resolve_english_word(word: str, resources: DsPhonemeResources) -> list[str]:
    resources.ensure_language_loaded("en")
    entries = resources.entries_by_lang.get("en") or {}
    if not entries:
        resources.ensure_language_loaded("default")
        entries = resources.entries_by_lang.get("default") or {}
    folded_word = fold_latin_lyric_text(word)
    cleaned = re.sub(r"^[^A-Za-z']+|[^A-Za-z']+$", "", folded_word).strip("'").lower()
    if not cleaned:
        return []
    if cleaned in entries:
        return list(entries[cleaned])

    cmu = _get_cmudict()
    arpabet_phones: list[str] | None = None
    if cmu:
        cands = cmu.get(cleaned) or (cmu.get(cleaned.replace("'", "")) if "'" in cleaned else None)
        if cands:
            arpabet_phones = [re.sub(r"[012]$", "", p).lower() for p in cands[0]]

    if arpabet_phones is None:
        tokens = english_tokens(cleaned)
        arpabet_phones = []
        for tok in tokens:
            sym = tok.symbol.lower()
            mapped = _IPA_TO_ARPABET.get(sym)
            if mapped is not None:
                arpabet_phones.extend(mapped)
            else:
                arpabet_phones.append(sym)

    reps = resources.replacements_by_lang.get("en", {})
    out: list[str] = []
    for sym in arpabet_phones:
        cand = reps.get(sym, sym)
        norm = (
            resources.normalize_symbol(cand, "en")
            or resources.normalize_symbol(sym, "en")
            or resources.normalize_symbol(sym, "")
        )
        if not norm:
            raise PhonemeError(f"English phoneme '{sym}' from '{word}' is unsupported by DiffSinger voicebank")
        out.append(norm)
    return out


def _resolve_cantonese_text(raw: str, resources: DsPhonemeResources, *, jyutping_overrides: list[str] | None = None) -> list[str]:
    resources.ensure_language_loaded("yue")
    entries = resources.entries_by_lang.get("yue") or {}
    if not entries:
        resources.ensure_language_loaded("default")
        entries = resources.entries_by_lang.get("default") or {}
    if not entries:
        raise PhonemeError("DiffSinger voicebank has no Cantonese (yue) phoneme dictionary")
    out: list[str] = []
    syllables = jyutping_overrides if jyutping_overrides is not None else cantonese_jyutping_syllables(raw)
    for syl in syllables:
        base = re.sub(r"\d+$", "", syl).lower()
        if syl in entries:
            out.extend(entries[syl])
        elif base in entries:
            out.extend(entries[base])
        elif f"yue/{syl}" in entries:
            out.extend(entries[f"yue/{syl}"])
        elif f"yue/{base}" in entries:
            out.extend(entries[f"yue/{base}"])
        else:
            raise PhonemeError(f"Cantonese syllable '{syl}' unsupported by DiffSinger voicebank")
    return out


def _effective_lang(note: Note, track_or_lang: Any, diffsinger_language: str = "") -> str:
    fallback = track_or_lang if isinstance(track_or_lang, str) else getattr(track_or_lang, "language", "")
    return str(note.language or diffsinger_language or fallback or "zh").strip().lower()


def resolve_note_diffsinger_phonemes(
    note: Note,
    track_language: str,
    resources: DsPhonemeResources,
    *,
    diffsinger_language: str = "",
    pinyin_override: str | None = None,
    jyutping_override: str | None = None,
) -> tuple[list[str], bool]:
    """Resolve one BDF Studio Note's lyrics/manual phonemes into voicebank DiffSinger tokens."""
    has_phrase_override = bool(pinyin_override or jyutping_override)
    has_locked = any(bool(getattr(ph, "locked", False)) for ph in note.phonemes) if note.phonemes else False
    if note.phonemes and not (has_phrase_override and not has_locked):
        auto_lang = _effective_lang(note, track_language, "")
        try:
            automatic = [token.symbol for token in phonemes_for_text(note.lyric, auto_lang)]
        except PhonemeError:
            automatic = []
        current = [ph.symbol for ph in note.phonemes]
        if has_locked or not (automatic and current == automatic):
            lang = _effective_lang(note, track_language, diffsinger_language).split("-")[0]
            resources.ensure_language_loaded(lang)
            resolved: list[str] = []
            all_found = True
            for ph in note.phonemes:
                sym = resources.normalize_symbol(ph.symbol, lang) or resources.normalize_symbol(ph.symbol, "")
                if sym is None:
                    all_found = False
                    break
                resolved.append(sym)
            if all_found and resolved:
                return resolved, False

    raw = str(note.lyric or "").strip()
    if not raw:
        return ["SP"], True
    if raw in {"SP", "sp", "pau", "sil", "R"}:
        return ["SP"], True
    if raw in {"AP", "ap", "br"}:
        return ["AP"], True

    lang = _effective_lang(note, track_language, diffsinger_language)
    if lang in {"ja", "jp", "japanese"}:
        return _resolve_japanese_text(raw, resources), False
    if lang in {"en", "en-us", "en-gb", "english"}:
        phones: list[str] = []
        for word in raw.split():
            phones.extend(_resolve_english_word(word, resources))
        if not phones:
            raise PhonemeError(f"no English DiffSinger phonemes resolved for '{raw}'")
        return phones, False
    if lang in {"yue", "cantonese", "zh-hk"}:
        override_list: list[str] | None = None
        if jyutping_override:
            override_list = [part for part in str(jyutping_override).strip().split() if part]
            han_chars = [ch for ch in raw if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff"]
            if han_chars and len(override_list) != len(han_chars):
                raise PhonemeError(
                    f"jyutping_override count ({len(override_list)}) does not match Cantonese lyric length ({len(han_chars)}) for '{raw}'"
                )
        return _resolve_cantonese_text(raw, resources, jyutping_overrides=override_list), False

    normalized_raw = fold_latin_lyric_text(raw)
    if lang in {"mixed", "multilingual", "zh-en", "en-zh"}:
        remainder = re.sub(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}|[\s，。！？、,.!?]+", "", normalized_raw)
        if remainder:
            raise PhonemeError(f"unsupported characters in mixed DiffSinger lyric '{raw}': '{remainder}'")
        phones = []
        for token in re.findall(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}", normalized_raw):
            if "\u3400" <= token[0] <= "\u9fff" or "\uf900" <= token[0] <= "\ufaff":
                multi_py = lazy_pinyin(token, style=Style.NORMAL, errors=lambda _: []) if len(token) > 1 else []
                for char_idx, ch in enumerate(token):
                    override = pinyin_override if len(normalized_raw) == 1 else (multi_py[char_idx] if char_idx < len(multi_py) else None)
                    phones.extend(_resolve_mandarin_char(ch, resources, pinyin_override=override))
            else:
                phones.extend(_resolve_english_word(token, resources))
        if not phones:
            raise PhonemeError(f"no mixed DiffSinger phonemes resolved for '{raw}'")
        return phones, False

    if lang in {"mixed-yue", "yue-en", "en-yue", "cantonese-english"}:
        remainder = re.sub(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}|[\s，。！？、,.!?]+", "", normalized_raw)
        if remainder:
            raise PhonemeError(f"unsupported characters in mixed Cantonese/English DiffSinger lyric '{raw}': '{remainder}'")
        phones = []
        for token in re.findall(rf"[\u3400-\u9fff\uf900-\ufaff]+|{_ENGLISH_WORD_PATTERN}", normalized_raw):
            if "\u3400" <= token[0] <= "\u9fff" or "\uf900" <= token[0] <= "\ufaff":
                phones.extend(_resolve_cantonese_text(token, resources, jyutping_overrides=[jyutping_override] if jyutping_override and len(token) == 1 else None))
            else:
                phones.extend(_resolve_english_word(token, resources))
        if not phones:
            raise PhonemeError(f"no mixed Cantonese/English DiffSinger phonemes resolved for '{raw}'")
        return phones, False

    # Mandarin default
    han_chars = [ch for ch in raw if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff"]
    multi_pinyin = lazy_pinyin("".join(han_chars), style=Style.NORMAL, errors=lambda _: []) if len(han_chars) > 1 else []
    han_idx = 0
    phones = []
    for ch in raw:
        if ch.isspace() or ch in "，。！？、,.!?":
            continue
        if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff":
            override = pinyin_override if len(han_chars) == 1 else (multi_pinyin[han_idx] if han_idx < len(multi_pinyin) else None)
            han_idx += 1
            phones.extend(_resolve_mandarin_char(ch, resources, pinyin_override=override))
        else:
            raise PhonemeError(f"Mandarin DiffSinger lyrics contain unsupported character '{ch}'")
    if not phones:
        raise PhonemeError(f"no Mandarin DiffSinger phonemes resolved for '{raw}'")
    return phones, False


def build_diffsinger_note_sequence(
    notes: list[Note],
    project,
    track_language: str,
    resources: DsPhonemeResources,
    *,
    diffsinger_language: str = "",
    continuation_seed: dict | None = None,
) -> list[ResolvedNotePhonemes]:
    """Resolve an ordered list of BDF Studio Notes including '-'/'+' melisma continuations and manual timings."""
    ordered = sorted(notes, key=lambda n: (n.start_ticks, n.pitch, n.id))
    result: list[ResolvedNotePhonemes] = []
    last_vowel: str | None = None
    if continuation_seed:
        seed_lyric = str(continuation_seed.get("lyric") or "").strip()
        seed_lang = str(continuation_seed.get("language") or track_language)
        seed_syms = list(continuation_seed.get("phoneme_symbols") or [])
        seed_phones: list[str] = []
        for sym in seed_syms:
            norm = resources.normalize_symbol(str(sym), diffsinger_language or seed_lang) or resources.normalize_symbol(str(sym), "")
            if norm:
                seed_phones.append(norm)
        if not seed_phones and seed_lyric and seed_lyric not in {"-", "+"}:
            try:
                from bdf_studio.core.models import Note as _Note
                dummy = _Note(id="__seed__", start_ticks=0, duration_ticks=480, pitch=60, lyric=seed_lyric, language=seed_lang)
                seed_phones, seed_is_rest = resolve_note_diffsinger_phonemes(
                    dummy,
                    seed_lang,
                    resources,
                    diffsinger_language=diffsinger_language,
                )
                if seed_is_rest:
                    seed_phones = []
            except Exception:
                seed_phones = []
        for p in seed_phones:
            if resources.is_vowel(p) and p not in {"SP", "AP"}:
                last_vowel = p

    # Precompute phrase-level Mandarin/Cantonese G2P context across consecutive
    # single-Han-character notes so polyphones disambiguate accurately.
    phrase_pinyin_by_idx: dict[int, str] = {}
    phrase_jyutping_by_idx: dict[int, str] = {}
    run_indices: list[int] = []
    run_chars: list[str] = []
    run_kind: str = ""

    def _flush_han_run() -> None:
        nonlocal run_indices, run_chars, run_kind
        if len(run_chars) >= 2:
            joined = "".join(run_chars)
            if run_kind == "zh":
                pys = lazy_pinyin(joined, style=Style.NORMAL, errors=lambda _: [])
                if len(pys) == len(run_indices):
                    for r_idx, py in zip(run_indices, pys, strict=False):
                        if py:
                            phrase_pinyin_by_idx[r_idx] = py
            elif run_kind == "yue":
                try:
                    jps = cantonese_jyutping_syllables(joined)
                except Exception:
                    jps = []
                if len(jps) == len(run_indices):
                    for r_idx, jp in zip(run_indices, jps, strict=False):
                        if jp:
                            phrase_jyutping_by_idx[r_idx] = jp
        run_indices = []
        run_chars = []
        run_kind = ""

    for idx, note in enumerate(ordered):
        raw = str(note.lyric or "").strip()
        lang = _effective_lang(note, track_language, diffsinger_language)
        is_single_han = len(raw) == 1 and ("\u3400" <= raw <= "\u9fff" or "\uf900" <= raw <= "\ufaff")
        has_locked = any(bool(getattr(ph, "locked", False)) for ph in note.phonemes) if note.phonemes else False
        is_auto_unlocked = False
        if is_single_han and note.phonemes and not has_locked:
            auto_lang = _effective_lang(note, track_language, "")
            try:
                automatic = [token.symbol for token in phonemes_for_text(note.lyric, auto_lang)]
            except PhonemeError:
                automatic = []
            current = [ph.symbol for ph in note.phonemes]
            is_auto_unlocked = bool(automatic and current == automatic)
        if is_single_han and (not note.phonemes or is_auto_unlocked):
            kind = "yue" if lang in {"yue", "cantonese", "zh-hk", "mixed-yue", "yue-en", "en-yue", "cantonese-english"} else ("zh" if lang not in {"ja", "jp", "japanese", "en", "en-us", "en-gb", "english"} else "")
            if kind and (not run_kind or run_kind == kind):
                run_kind = kind
                run_indices.append(idx)
                run_chars.append(raw)
                continue
            _flush_han_run()
            if kind:
                run_kind = kind
                run_indices.append(idx)
                run_chars.append(raw)
        elif raw not in {"-", "+"}:
            _flush_han_run()
    _flush_han_run()

    for idx, note in enumerate(ordered):
        start_ms = float(project.ticks_to_seconds(note.start_ticks) * 1000.0)
        end_ms = float(project.ticks_to_seconds(note.end_ticks) * 1000.0)
        raw = str(note.lyric or "").strip()
        has_locked_phonemes = any(bool(getattr(p, "locked", False)) for p in note.phonemes) if note.phonemes else False
        if raw in {"-", "+"} and not has_locked_phonemes:
            if last_vowel is None:
                raise PhonemeError(f"melisma continuation '{raw}' cannot appear before a sung lyric note")
            result.append(
                ResolvedNotePhonemes(
                    note_index=idx,
                    note_id=note.id,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    midi=int(note.pitch),
                    phonemes=[last_vowel],
                    is_vowel=[True],
                    is_glide=[False],
                    is_extension=True,
                    is_rest=False,
                )
            )
            continue

        phones, is_rest = resolve_note_diffsinger_phonemes(
            note,
            track_language,
            resources,
            diffsinger_language=diffsinger_language,
            pinyin_override=phrase_pinyin_by_idx.get(idx),
            jyutping_override=phrase_jyutping_by_idx.get(idx),
        )
        is_v = [resources.is_vowel(p) for p in phones]
        is_g = [resources.is_glide(p) for p in phones]
        if is_rest:
            last_vowel = None
        else:
            for p, v in zip(phones, is_v, strict=False):
                if v and p not in {"SP", "AP"}:
                    last_vowel = p
        manual_durs: list[float] | None = None
        manual_first_onset: float | None = None
        manual_locked = any(bool(getattr(p, "locked", False)) for p in note.phonemes) if note.phonemes else False
        if (
            manual_locked
            and note.phonemes
            and len(note.phonemes) == len(phones)
            and all(float(p.duration_ms) > 0.0 for p in note.phonemes)
        ):
            manual_durs = [max(5.0, float(p.duration_ms)) for p in note.phonemes]
            manual_first_onset = float(note.phonemes[0].start_ms)
        result.append(
            ResolvedNotePhonemes(
                note_index=idx,
                note_id=note.id,
                start_ms=start_ms,
                end_ms=end_ms,
                midi=int(note.pitch),
                phonemes=phones,
                is_vowel=is_v,
                is_glide=is_g,
                is_extension=False,
                is_rest=is_rest,
                manual_durations_ms=manual_durs,
                manual_first_onset_ms=manual_first_onset,
                manual_locked=manual_locked,
            )
        )
    return result
