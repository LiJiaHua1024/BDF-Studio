"""Local OpenUtau DiffSinger voicebank and nsf_hifigan vocoder registry & safe importer."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import zipfile
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from bdf_studio.core.platform_utils import (
    env_get,
    is_absolute_filesystem_path,
    sanitize_filename_component,
)

logger = logging.getLogger(__name__)

ENV_VOICEBANKS_DIR = "BDF_STUDIO_DIFFSINGER_DIR"
ENV_VOCODERS_DIR = "BDF_STUDIO_DIFFSINGER_VOCODER_DIR"
_MAX_UNZIP_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB safety guard against malformed/bomb archives
_MAX_UNZIP_MEMBERS = 4096
_UNZIP_CHUNK_BYTES = 256 * 1024
_DIFFSINGER_ARCHIVE_ALLOWED_EXTENSIONS = frozenset({
    "",
    ".yaml",
    ".yml",
    ".onnx",
    ".txt",
    ".json",
    ".csv",
    ".tsv",
    ".md",
    ".rst",
    ".ini",
    ".cfg",
    ".conf",
    ".png",
    ".jpg",
    ".jpeg",
    ".bmp",
    ".gif",
    ".webp",
    ".ico",
    ".svg",
    ".wav",
    ".flac",
    ".ogg",
    ".mp3",
    ".frq",
    ".pmk",
    ".emb",
    ".npy",
    ".npz",
    ".pt",
    ".pth",
    ".bin",
    ".ckpt",
    ".ust",
    ".ustx",
    ".mid",
    ".midi",
    ".xml",
    ".license",
})
_DISALLOWED_PLUGIN_BUNDLE_SUFFIXES = (".vst3", ".component", ".lv2", ".app", ".framework")


def default_diffsinger_dirs(data_dir: Path | None = None) -> tuple[Path, Path]:
    if data_dir is not None:
        base = Path(data_dir) / "diffsinger"
    else:
        raw_data_dir = (env_get("BDF_STUDIO_DATA_DIR", "") or "").strip()
        base = (
            Path(raw_data_dir).expanduser().resolve() / "diffsinger"
            if raw_data_dir
            else (Path(__file__).resolve().parents[2] / "data" / "diffsinger")
        )
    vb_env = (env_get(ENV_VOICEBANKS_DIR, "") or "").strip()
    voc_env = (env_get(ENV_VOCODERS_DIR, "") or "").strip()
    voicebanks_dir = Path(vb_env).expanduser().resolve() if vb_env else (base / "voicebanks")
    vocoders_dir = Path(voc_env).expanduser().resolve() if voc_env else (base / "vocoders")
    return voicebanks_dir, vocoders_dir


def _decode_cjk_bytes(raw: bytes) -> str | None:
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    try:
        s_sjis = raw.decode("cp932")
    except UnicodeDecodeError:
        s_sjis = None
    try:
        s_gb2312 = raw.decode("gb2312")
    except UnicodeDecodeError:
        s_gb2312 = None
    if s_sjis is not None:
        has_hw_kata = any("｡" <= ch <= "ﾟ" for ch in s_sjis)
        if s_gb2312 is not None and (has_hw_kata or not any("぀" <= ch <= "ヿ" for ch in s_sjis)):
            return s_gb2312
        return s_sjis
    if s_gb2312 is not None:
        return s_gb2312
    for enc in ("gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _read_yaml_file(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    decoded = _decode_cjk_bytes(raw)
    if decoded is None:
        return {}
    try:
        loaded = yaml.safe_load(decoded)
        return dict(loaded) if isinstance(loaded, dict) else {}
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML in {path.name}: {exc}") from exc


def _read_text_with_fallback(path: Path) -> str:
    raw = path.read_bytes()
    decoded = _decode_cjk_bytes(raw)
    if decoded is not None:
        return decoded
    return raw.decode("latin-1", errors="replace")


def _parse_character_metadata(vb_dir: Path, config_dir: Path) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    for folder in (config_dir, vb_dir):
        char_txt = folder / "character.txt"
        if char_txt.is_file() and "name" not in meta:
            for line in _read_text_with_fallback(char_txt).splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    key = k.strip().lower()
                    val = v.strip()
                    if key == "name" and val:
                        meta["name"] = val
                    elif key == "author" and val:
                        meta["author"] = val
        char_yaml = folder / "character.yaml"
        if char_yaml.is_file():
            try:
                ydata = _read_yaml_file(char_yaml)
            except ValueError:
                ydata = {}
            if not meta.get("name") and ydata.get("name"):
                meta["name"] = str(ydata["name"]).strip()
            if not meta.get("author") and ydata.get("author"):
                meta["author"] = str(ydata["author"]).strip()
            if ydata.get("portrait"):
                meta["portrait"] = str(ydata["portrait"]).strip()
            if ydata.get("subbanks") and "subbanks" not in meta:
                meta["subbanks"] = ydata["subbanks"]
    return meta


def _resolve_relative_path_checked(
    base_dir: Path,
    raw: Any,
    *,
    boundary_dir: Path | None = None,
) -> tuple[Path | None, bool]:
    raw_str = str(raw or "").strip()
    if not raw_str:
        return None, False
    text = raw_str.replace("\\", "/")
    if (
        any(ch in text for ch in ("\0", "\r", "\n"))
        or is_absolute_filesystem_path(raw_str)
        or is_absolute_filesystem_path(text)
        or text.startswith("/")
        or Path(text).is_absolute()
        or (len(text) >= 2 and text[0].isascii() and text[0].isalpha() and text[1] == ":")
    ):
        logger.warning("Rejected absolute DiffSinger config path reference: %r", raw)
        return None, True
    limit_dir = (boundary_dir if boundary_dir is not None else base_dir).resolve()
    candidate = (base_dir / text).resolve()
    if not candidate.is_relative_to(limit_dir):
        logger.warning("Rejected out-of-bounds DiffSinger config path reference %r (boundary=%s)", raw, limit_dir)
        return None, True
    return candidate, False


def _resolve_relative_path(
    base_dir: Path,
    raw: Any,
    *,
    boundary_dir: Path | None = None,
) -> Path | None:
    resolved, _rejected = _resolve_relative_path_checked(base_dir, raw, boundary_dir=boundary_dir)
    return resolved


def _extract_languages(config_dir: Path, root_dir: Path, cfg: dict[str, Any]) -> list[str]:
    langs: list[str] = []
    lang_ref = str(cfg.get("languages") or "languages.json").strip()
    search_folders: list[Path] = [config_dir]
    if root_dir.resolve() != config_dir.resolve():
        search_folders.append(root_dir)

    lang_file: Path | None = None
    for folder in search_folders:
        cand = _resolve_relative_path(folder, lang_ref, boundary_dir=root_dir)
        if cand is not None and cand.is_file():
            lang_file = cand
            break
    if lang_file is None:
        for folder in search_folders:
            fallback = folder / "languages.json"
            if fallback.is_file():
                lang_file = fallback
                break

    if lang_file is not None and lang_file.is_file():
        try:
            data = json.loads(lang_file.read_bytes().decode("utf-8-sig"))
            if isinstance(data, dict):
                for key in data:
                    code = str(key).strip().lower()
                    if code and code not in langs:
                        langs.append(code)
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    # Also discover dsdict-<lang>.yaml in config_dir, dsdur, or vb_root
    seen_folders: set[Path] = set()
    for folder in (config_dir, config_dir / "dsdur", root_dir, root_dir / "dsdur"):
        if not folder.is_dir():
            continue
        resolved_folder = folder.resolve()
        if resolved_folder in seen_folders:
            continue
        seen_folders.add(resolved_folder)
        for p in sorted(folder.glob("dsdict*.yaml")):
            stem = p.stem.lower()
            if stem.startswith("dsdict-"):
                code = stem.split("dsdict-", 1)[1].strip()
                if code and code not in langs:
                    langs.append(code)
            elif stem == "dsdict":
                # Generic dsdict without suffix: assume zh/ja/en depending on phonemes or directory clues
                pass
    if not langs:
        # Infer cleanly from phonemes filename or dsdict hints when languages.json is absent
        langs.append("ja" if any("ja" in p.name.lower() for p in config_dir.glob("*")) else "zh")
    return langs


def _extract_speakers(
    config_dir: Path,
    cfg: dict[str, Any],
    *,
    boundary_dir: Path | None = None,
) -> tuple[list[str], list[str]]:
    raw = cfg.get("speakers")
    if not isinstance(raw, list):
        return [], []
    names: list[str] = []
    emb_paths: list[str] = []
    limit_dir = boundary_dir if boundary_dir is not None else config_dir
    for entry in raw:
        stem = str(entry or "").strip().replace("\\", "/")
        if not stem:
            continue
        emb_file = (
            _resolve_relative_path(config_dir, f"{stem}.emb", boundary_dir=limit_dir)
            or _resolve_relative_path(config_dir, stem, boundary_dir=limit_dir)
        )
        display = Path(stem).name
        if emb_file is not None and emb_file.is_file():
            names.append(display)
            emb_paths.append(str(emb_file))
    return names, emb_paths


@dataclass
class DiffSingerMelSpec:
    sample_rate: int = 44100
    hop_size: int = 512
    win_size: int = 2048
    fft_size: int = 2048
    num_mel_bins: int = 128
    mel_fmin: float = 40.0
    mel_fmax: float = 16000.0
    mel_base: str = "10"
    mel_scale: str = "slaney"

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> DiffSingerMelSpec:
        return cls(
            sample_rate=int(cfg.get("sample_rate", cfg.get("audio_sample_rate", 44100)) or 44100),
            hop_size=int(cfg.get("hop_size", 512) or 512),
            win_size=int(cfg.get("win_size", 2048) or 2048),
            fft_size=int(cfg.get("fft_size", 2048) or 2048),
            num_mel_bins=int(cfg.get("num_mel_bins", cfg.get("audio_num_mel_bins", 128)) or 128),
            mel_fmin=float(cfg.get("mel_fmin", cfg.get("fmin", 40.0)) if cfg.get("mel_fmin", cfg.get("fmin", 40.0)) is not None else 40.0),
            mel_fmax=float(cfg.get("mel_fmax", cfg.get("fmax", 16000.0)) if cfg.get("mel_fmax", cfg.get("fmax", 16000.0)) is not None else 16000.0),
            mel_base=str(cfg.get("mel_base", "10") or "10").lower(),
            mel_scale=str(cfg.get("mel_scale", "slaney") or "slaney").lower(),
        )


@dataclass
class DiffSingerVocoderInfo:
    id: str
    name: str
    root_dir: str
    config_path: str
    model_path: str
    mel_spec: DiffSingerMelSpec
    pitch_controllable: bool = True
    ready: bool = True
    source: str = "standalone"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "root_dir": self.root_dir,
            "config_path": self.config_path,
            "model_path": self.model_path,
            "mel_spec": asdict(self.mel_spec),
            "pitch_controllable": self.pitch_controllable,
            "ready": self.ready,
            "source": self.source,
        }


@dataclass
class DiffSingerVoicebank:
    id: str
    name: str
    author: str
    root_dir: str
    config_dir: str
    config_path: str
    acoustic_path: str
    phonemes_path: str
    languages: list[str]
    speakers: list[str]
    speaker_emb_paths: list[str]
    mel_spec: DiffSingerMelSpec
    bundled_vocoder_id: str | None = None
    has_dur: bool = False
    has_linguistic: bool = False
    has_pitch: bool = False
    has_variance: bool = False
    dur_path: str = ""
    linguistic_path: str = ""
    pitch_path: str = ""
    variance_path: str = ""
    variance_capabilities: dict[str, Any] = field(default_factory=dict)
    module_configs: dict[str, dict[str, Any]] = field(default_factory=dict)
    raw_config: dict[str, Any] = field(default_factory=dict)
    ready: bool = True
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "author": self.author,
            "root_dir": self.root_dir,
            "config_dir": self.config_dir,
            "config_path": self.config_path,
            "languages": list(self.languages),
            "speakers": list(self.speakers),
            "bundled_vocoder_id": self.bundled_vocoder_id,
            "has_dur": self.has_dur,
            "has_linguistic": self.has_linguistic,
            "has_pitch": self.has_pitch,
            "has_variance": self.has_variance,
            "mel_spec": asdict(self.mel_spec),
            "variance_capabilities": dict(self.variance_capabilities),
            "ready": self.ready,
            "warnings": list(self.warnings),
        }


def is_vocoder_compatible(
    voicebank: DiffSingerVoicebank,
    vocoder: DiffSingerVocoderInfo,
) -> tuple[bool, list[str]]:
    """Verify acoustic mel parameters match the vocoder (allowing e/10 base conversion)."""
    reasons: list[str] = []
    vm = voicebank.mel_spec
    om = vocoder.mel_spec
    if vm.sample_rate != om.sample_rate:
        reasons.append(f"sample_rate mismatch ({vm.sample_rate} vs {om.sample_rate})")
    if vm.hop_size != om.hop_size:
        reasons.append(f"hop_size mismatch ({vm.hop_size} vs {om.hop_size})")
    if vm.fft_size != om.fft_size:
        reasons.append(f"fft_size mismatch ({vm.fft_size} vs {om.fft_size})")
    if vm.num_mel_bins != om.num_mel_bins:
        reasons.append(f"num_mel_bins mismatch ({vm.num_mel_bins} vs {om.num_mel_bins})")
    if abs(vm.mel_fmin - om.mel_fmin) > 1.0 or abs(vm.mel_fmax - om.mel_fmax) > 10.0:
        reasons.append(
            f"mel frequency bounds mismatch ([{vm.mel_fmin}, {vm.mel_fmax}] vs [{om.mel_fmin}, {om.mel_fmax}])"
        )
    if vm.mel_scale != om.mel_scale:
        reasons.append(f"mel_scale mismatch ({vm.mel_scale} vs {om.mel_scale})")
    return len(reasons) == 0, reasons


def _validate_zip_member(info: zipfile.ZipInfo) -> PurePosixPath:
    name = info.filename.replace("\\", "/")
    if not name or name.startswith("/") or ":" in name:
        raise ValueError(f"unsafe archive entry path rejected: {info.filename!r}")
    # Reject Unix symlinks inside zips (external_attr holds st_mode in high 16 bits)
    mode = (info.external_attr >> 16) & 0o170000
    if mode == stat.S_IFLNK:
        raise ValueError(f"symlink archive entry rejected: {info.filename!r}")
    parts = PurePosixPath(name).parts
    if any(part in {"", ".", ".."} for part in parts if part != "."):
        if any(part == ".." for part in parts):
            raise ValueError(f"path traversal archive entry rejected: {info.filename!r}")
    cleaned_parts = [p for p in parts if p not in {"", "."}]
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    for part in cleaned_parts:
        stem = part.split(".", 1)[0].strip().upper()
        if stem in reserved:
            raise ValueError(f"Windows reserved filename rejected in archive: {info.filename!r}")
    clean = PurePosixPath(*cleaned_parts)
    return clean


def _open_zip_with_legacy_encoding(archive_path: Path) -> zipfile.ZipFile:
    """Open ZIP honoring UTF-8 flag bits and decoding legacy non-UTF-8 entries as cp932 (or GBK fallback)."""
    for enc in ("cp932", "gbk", None):
        try:
            kwargs = {"metadata_encoding": enc} if enc is not None else {}
            zf = zipfile.ZipFile(archive_path, "r", **kwargs)
            _ = [info.filename for info in zf.infolist()]
            return zf
        except UnicodeDecodeError:
            continue
    return zipfile.ZipFile(archive_path, "r")


def _safe_extract_zip(archive_path: Path, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    # Try UTF-8 flag entries first, decoding legacy non-UTF-8 headers as cp932 (with GBK fallback)
    try:
        with _open_zip_with_legacy_encoding(archive_path) as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_UNZIP_MEMBERS:
                raise ValueError(f"archive contains too many entries (limit {_MAX_UNZIP_MEMBERS})")
            total_bytes = sum(max(0, int(info.file_size)) for info in infos)
            if total_bytes > _MAX_UNZIP_BYTES:
                raise ValueError(f"archive uncompressed size exceeds {_MAX_UNZIP_BYTES} bytes safety limit")
            actual_total = 0
            for info in infos:
                rel = _validate_zip_member(info)
                if not rel.parts:
                    continue
                if any(part.lower().endswith(_DISALLOWED_PLUGIN_BUNDLE_SUFFIXES) for part in rel.parts):
                    raise ValueError(f"disallowed native plug-in or executable bundle in DiffSinger archive: {info.filename!r}")
                if not info.is_dir():
                    member_suffix = rel.suffix.lower()
                    if member_suffix not in _DIFFSINGER_ARCHIVE_ALLOWED_EXTENSIONS:
                        raise ValueError(
                            f"unsupported file extension {member_suffix!r} in DiffSinger archive: {info.filename!r}"
                        )
                target = (dest_resolved / Path(*rel.parts)).resolve()
                try:
                    target.relative_to(dest_resolved)
                except ValueError as exc:
                    raise ValueError(f"zip-slip attempt blocked: {info.filename!r}") from exc
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    declared_member_size = max(0, int(info.file_size))
                    member_written = 0
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        while True:
                            chunk = src.read(_UNZIP_CHUNK_BYTES)
                            if not chunk:
                                break
                            member_written += len(chunk)
                            actual_total += len(chunk)
                            if actual_total > _MAX_UNZIP_BYTES:
                                raise ValueError(
                                    f"archive uncompressed size exceeds {_MAX_UNZIP_BYTES} bytes safety limit"
                                )
                            if member_written > declared_member_size:
                                raise ValueError(
                                    f"archive entry uncompressed size exceeds declared header size: {info.filename!r}"
                                )
                            dst.write(chunk)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, zlib.error, RuntimeError) as exc:
        raise ValueError(f"invalid or corrupted zip archive: {exc}") from exc


def _collapse_single_top_dir(extracted_dir: Path) -> Path:
    entries = [p for p in extracted_dir.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return extracted_dir


def _find_subbank_configs(root: Path, filename: str) -> list[Path]:
    hits: list[Path] = []
    for p in sorted(root.rglob(filename)):
        if "__MACOSX" in p.parts:
            continue
        hits.append(p)
    return hits


_GENERIC_IMPORT_NAMES = frozenset({
    "",
    "upload",
    "package",
    "archive",
    "voicebank",
    "vocoder",
    "diffsinger",
    "diffsinger-pack",
    "extracted",
})


def _is_generic_import_name(value: str | None) -> bool:
    cleaned = str(value or "").strip().lower()
    if cleaned in _GENERIC_IMPORT_NAMES:
        return True
    slug = sanitize_filename_component(cleaned, fallback="", preserve_spaces=False).lower()
    return slug in _GENERIC_IMPORT_NAMES


def _derive_import_name_hint(content_root: Path, requested_hint: str | None) -> str:
    cleaned = str(requested_hint or "").strip()
    if cleaned and not _is_generic_import_name(cleaned):
        return cleaned
    char_name = str(_parse_character_metadata(content_root, content_root).get("name") or "").strip()
    if char_name and not _is_generic_import_name(char_name):
        return char_name
    for cfg_path in _find_subbank_configs(content_root, "dsconfig.yaml"):
        cfg_char = str(_parse_character_metadata(content_root, cfg_path.parent).get("name") or "").strip()
        if cfg_char and not _is_generic_import_name(cfg_char):
            return cfg_char
        if cfg_path.parent != content_root:
            sub_name = cfg_path.parent.name.strip()
            if (
                sub_name.lower() not in {"dsmain", "main", "configs", "dsdur", "dspitch", "dsvariance"}
                and not _is_generic_import_name(sub_name)
            ):
                return sub_name
    for voc_cfg_path in _find_subbank_configs(content_root, "vocoder.yaml"):
        try:
            voc_cfg = _read_yaml_file(voc_cfg_path)
        except ValueError:
            voc_cfg = {}
        voc_name = str(voc_cfg.get("name") or "").strip()
        if voc_name and not _is_generic_import_name(voc_name):
            return voc_name
        if voc_cfg_path.parent != content_root and not _is_generic_import_name(voc_cfg_path.parent.name):
            return voc_cfg_path.parent.name.strip()
    if not _is_generic_import_name(content_root.name):
        return content_root.name
    return cleaned or "diffsinger-pack"


class DiffSingerLibrary:
    """Manage local OpenUtau DiffSinger voicebanks and nsf_hifigan vocoders."""

    def __init__(self, data_dir: Path | None = None, *, voicebanks_dir: Path | None = None, vocoders_dir: Path | None = None):
        default_vb, default_voc = default_diffsinger_dirs(data_dir)
        self.voicebanks_dir = Path(voicebanks_dir) if voicebanks_dir is not None else default_vb
        self.vocoders_dir = Path(vocoders_dir) if vocoders_dir is not None else default_voc
        self.voicebanks_dir.mkdir(parents=True, exist_ok=True)
        self.vocoders_dir.mkdir(parents=True, exist_ok=True)
        self._cache_lock = threading.RLock()
        self._vb_cache: tuple[tuple[Any, ...], list[DiffSingerVoicebank]] | None = None
        self._voc_cache: tuple[tuple[Any, ...], list[DiffSingerVocoderInfo]] | None = None

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._vb_cache = None
            self._voc_cache = None

    @staticmethod
    def _dir_snapshot(root: Path, watched_files: tuple[str, ...] = ()) -> tuple[Any, ...]:
        if not root.exists():
            return (False,)
        try:
            root_st = root.stat()
            entries = sorted(
                (entry.name, entry.is_dir(follow_symlinks=False), entry.stat(follow_symlinks=False).st_mtime_ns)
                for entry in os.scandir(root)
            )
        except OSError:
            return (False,)
        file_stats: list[tuple[str, int, int]] = []
        for path_str in watched_files:
            if not path_str:
                continue
            try:
                st = os.stat(path_str)
                file_stats.append((path_str, st.st_mtime_ns, st.st_size))
            except OSError:
                file_stats.append((path_str, -1, -1))
        return (True, root_st.st_mtime_ns, tuple(entries), tuple(file_stats))

    def _parse_vocoder_config(self, cfg_path: Path, base_dir: Path, *, source: str = "standalone") -> DiffSingerVocoderInfo | None:
        cfg = _read_yaml_file(cfg_path)
        model_rel = str(cfg.get("model") or "").strip()
        try:
            rel = cfg_path.parent.resolve().relative_to(base_dir.resolve())
            vid = rel.as_posix() if rel.parts else cfg_path.parent.name
            pkg_root = (base_dir / rel.parts[0]).resolve() if rel.parts else cfg_path.parent.resolve()
        except ValueError:
            vid = f"bundled:{cfg_path.parent.name}"
            pkg_root = cfg_path.parent.resolve()
        model_path, model_rejected = (
            _resolve_relative_path_checked(cfg_path.parent, model_rel, boundary_dir=pkg_root)
            if model_rel
            else (None, False)
        )
        if model_path is None and not model_rejected:
            onnx_files = sorted(cfg_path.parent.glob("*.onnx"))
            model_path = onnx_files[0] if onnx_files else None
        ready = model_path is not None and model_path.is_file()
        vid = re.sub(r"[^A-Za-z0-9_.:/-]+", "-", vid).strip("/") or cfg_path.parent.name
        name = str(cfg.get("name") or cfg_path.parent.name).strip()
        return DiffSingerVocoderInfo(
            id=vid,
            name=name,
            root_dir=str(cfg_path.parent),
            config_path=str(cfg_path),
            model_path=str(model_path or ""),
            mel_spec=DiffSingerMelSpec.from_config(cfg),
            pitch_controllable=bool(cfg.get("pitch_controllable", True)),
            ready=ready,
            source=source,
        )

    def list_vocoders(self) -> list[DiffSingerVocoderInfo]:
        with self._cache_lock:
            if self._voc_cache is not None:
                cached_sig, cached_list = self._voc_cache
                watched = tuple(v.config_path for v in cached_list)
                sig = (
                    self._dir_snapshot(self.vocoders_dir, watched),
                    self._dir_snapshot(self.voicebanks_dir),
                )
                if sig == cached_sig:
                    return list(cached_list)

        vocoders: list[DiffSingerVocoderInfo] = []
        seen_paths: set[Path] = set()
        if self.vocoders_dir.exists():
            for cfg_path in _find_subbank_configs(self.vocoders_dir, "vocoder.yaml"):
                resolved = cfg_path.resolve()
                if resolved in seen_paths:
                    continue
                seen_paths.add(resolved)
                try:
                    info = self._parse_vocoder_config(cfg_path, self.vocoders_dir, source="standalone")
                except (ValueError, TypeError, OSError) as exc:
                    logger.warning("Skipping malformed DiffSinger vocoder config %s: %s", cfg_path, exc)
                    continue
                if info is not None and info.ready:
                    vocoders.append(info)
        if self.voicebanks_dir.exists():
            for cfg_path in _find_subbank_configs(self.voicebanks_dir, "vocoder.yaml"):
                resolved = cfg_path.resolve()
                if resolved in seen_paths:
                    continue
                seen_paths.add(resolved)
                try:
                    info = self._parse_vocoder_config(cfg_path, self.voicebanks_dir, source="bundled")
                except (ValueError, TypeError, OSError) as exc:
                    logger.warning("Skipping malformed bundled DiffSinger vocoder config %s: %s", cfg_path, exc)
                    continue
                if info is not None and info.ready:
                    vocoders.append(info)
        result = sorted(vocoders, key=lambda v: v.name.lower())
        watched = tuple(v.config_path for v in result)
        sig = (
            self._dir_snapshot(self.vocoders_dir, watched),
            self._dir_snapshot(self.voicebanks_dir),
        )
        with self._cache_lock:
            self._voc_cache = (sig, result)
        return list(result)

    def _parse_voicebank_config(self, cfg_path: Path) -> DiffSingerVoicebank:
        config_dir = cfg_path.parent
        cfg = _read_yaml_file(cfg_path)
        rel = config_dir.resolve().relative_to(self.voicebanks_dir.resolve())
        vb_root = self.voicebanks_dir / rel.parts[0] if rel.parts else config_dir
        vb_id = rel.as_posix() if rel.parts else config_dir.name
        char_meta = _parse_character_metadata(vb_root, config_dir)

        display_name = str(char_meta.get("name") or vb_root.name).strip()
        if rel.parts and len(rel.parts) > 1:
            sub = config_dir.name
            if sub.lower() not in {"dsmain", "main", "configs", "."} and sub.lower() not in display_name.lower():
                display_name = f"{display_name} ({sub})"

        warnings: list[str] = []
        acoustic_p, acoustic_rejected = _resolve_relative_path_checked(
            config_dir, cfg.get("acoustic"), boundary_dir=vb_root
        )
        if acoustic_rejected:
            warnings.append("rejected out-of-bounds acoustic path reference")
        elif acoustic_p is None:
            candidate = config_dir / "acoustic.onnx"
            acoustic_p = candidate if candidate.is_file() else None
        phonemes_rel = cfg.get("phonemes")
        phonemes_p, phonemes_rejected = (
            _resolve_relative_path_checked(config_dir, phonemes_rel, boundary_dir=vb_root)
            if phonemes_rel
            else (None, False)
        )
        if phonemes_rejected:
            warnings.append("rejected out-of-bounds phonemes path reference")
        elif phonemes_p is None:
            for fallback in ("phonemes.txt", "phonemes.json"):
                if (config_dir / fallback).is_file():
                    phonemes_p = config_dir / fallback
                    break

        dur_p = _resolve_relative_path(config_dir, cfg.get("dur"), boundary_dir=vb_root)
        ling_p = _resolve_relative_path(config_dir, cfg.get("linguistic"), boundary_dir=vb_root)
        pitch_p = _resolve_relative_path(config_dir, cfg.get("pitch"), boundary_dir=vb_root)
        var_p = _resolve_relative_path(config_dir, cfg.get("variance"), boundary_dir=vb_root)

        # Handle split subbank directories (dsdur/dsconfig.yaml, dspitch/dsconfig.yaml, dsvariance/dsconfig.yaml)
        module_configs: dict[str, dict[str, Any]] = {}
        for sub_name, attr in (("dsdur", "dur"), ("dsvariance", "variance"), ("dspitch", "pitch")):
            sub_cfg_file = next(
                (
                    cand
                    for cand in (config_dir / sub_name / "dsconfig.yaml", vb_root / sub_name / "dsconfig.yaml")
                    if cand.is_file()
                ),
                vb_root / sub_name / "dsconfig.yaml",
            )
            if sub_cfg_file.is_file():
                try:
                    sub_cfg = _read_yaml_file(sub_cfg_file)
                except (ValueError, OSError) as exc:
                    warnings.append(f"malformed {sub_name}/dsconfig.yaml ignored: {exc}")
                    continue
                sub_speakers, sub_emb_paths = _extract_speakers(sub_cfg_file.parent, sub_cfg, boundary_dir=vb_root)
                sub_phonemes = _resolve_relative_path(sub_cfg_file.parent, sub_cfg.get("phonemes"), boundary_dir=vb_root)
                sub_langs = _resolve_relative_path(sub_cfg_file.parent, sub_cfg.get("languages"), boundary_dir=vb_root)
                module_configs[attr] = {
                    "config_dir": str(sub_cfg_file.parent),
                    "config_path": str(sub_cfg_file),
                    "phonemes_path": str(sub_phonemes or phonemes_p or ""),
                    "languages_path": str(sub_langs or ""),
                    "speakers": sub_speakers,
                    "speaker_emb_paths": sub_emb_paths,
                    "raw_config": sub_cfg,
                }
                if attr == "dur" and dur_p is None and sub_cfg.get("dur"):
                    dur_p = _resolve_relative_path(sub_cfg_file.parent, sub_cfg.get("dur"), boundary_dir=vb_root)
                    if ling_p is None and sub_cfg.get("linguistic"):
                        ling_p = _resolve_relative_path(sub_cfg_file.parent, sub_cfg.get("linguistic"), boundary_dir=vb_root)
                    module_configs[attr]["linguistic_path"] = str(ling_p or "")
                    module_configs[attr]["model_path"] = str(dur_p or "")
                elif attr == "pitch" and pitch_p is None and sub_cfg.get("pitch"):
                    pitch_p = _resolve_relative_path(sub_cfg_file.parent, sub_cfg.get("pitch"), boundary_dir=vb_root)
                    p_ling = _resolve_relative_path(sub_cfg_file.parent, sub_cfg.get("linguistic"), boundary_dir=vb_root)
                    module_configs[attr]["linguistic_path"] = str(p_ling or ling_p or "")
                    module_configs[attr]["model_path"] = str(pitch_p or "")
                elif attr == "variance" and var_p is None and sub_cfg.get("variance"):
                    var_p = _resolve_relative_path(sub_cfg_file.parent, sub_cfg.get("variance"), boundary_dir=vb_root)
                    v_ling = _resolve_relative_path(sub_cfg_file.parent, sub_cfg.get("linguistic"), boundary_dir=vb_root)
                    module_configs[attr]["linguistic_path"] = str(v_ling or ling_p or "")
                    module_configs[attr]["model_path"] = str(var_p or "")

        bundled_vocoder_id: str | None = None
        voc_ref = str(cfg.get("vocoder") or "").strip()
        if voc_ref:
            # Resolve relative to config_dir (inside vb_root or voicebanks_dir), or bundled dsvocoder/
            resolved_voc_ref, voc_ref_rejected = _resolve_relative_path_checked(
                config_dir, voc_ref, boundary_dir=vb_root
            )
            if voc_ref_rejected:
                warnings.append("rejected out-of-bounds bundled vocoder path reference")
                voc_candidates: list[Path | None] = []
            else:
                voc_candidates = [
                    resolved_voc_ref,
                    config_dir / "dsvocoder",
                    vb_root / "dsvocoder",
                ]
            for voc_candidate in voc_candidates:
                if voc_candidate is None or not voc_candidate.is_dir():
                    continue
                voc_cfg = voc_candidate / "vocoder.yaml"
                if voc_cfg.is_file():
                    try:
                        info = self._parse_vocoder_config(voc_cfg, self.voicebanks_dir, source="bundled")
                    except (ValueError, TypeError, OSError) as exc:
                        warnings.append(f"invalid bundled vocoder config ({voc_cfg.name}): {exc}")
                        info = None
                    if info and info.ready:
                        bundled_vocoder_id = info.id
                        break

        speakers, speaker_emb_paths = _extract_speakers(config_dir, cfg, boundary_dir=vb_root)
        languages = _extract_languages(config_dir, vb_root, cfg)

        variance_caps = {
            "predict_dur": bool(cfg.get("predict_dur", dur_p is not None and dur_p.is_file())),
            "predict_energy": bool(cfg.get("predict_energy", False)),
            "predict_breathiness": bool(cfg.get("predict_breathiness", False)),
            "predict_voicing": bool(cfg.get("predict_voicing", False)),
            "predict_tension": bool(cfg.get("predict_tension", False)),
            "use_energy_embed": bool(cfg.get("useEnergyEmbed", cfg.get("use_energy_embed", False))),
            "use_breathiness_embed": bool(cfg.get("useBreathinessEmbed", cfg.get("use_breathiness_embed", False))),
            "use_tension_embed": bool(cfg.get("useTensionEmbed", cfg.get("use_tension_embed", False))),
            "use_voicing_embed": bool(cfg.get("useVoicingEmbed", cfg.get("use_voicing_embed", False))),
            "use_key_shift_embed": bool(cfg.get("useKeyShiftEmbed", cfg.get("use_key_shift_embed", False))),
            "use_continuous_acceleration": bool(
                cfg.get("useContinuousAcceleration", cfg.get("use_continuous_acceleration", False))
            ),
            "use_variable_depth": bool(cfg.get("use_variable_depth", cfg.get("use_shallow_diffusion", False))),
            "max_depth": float(cfg.get("max_depth", 1.0) or 1.0),
        }

        if acoustic_p is None or not acoustic_p.is_file():
            warnings.append("acoustic.onnx model file missing")
        if phonemes_p is None or not phonemes_p.is_file():
            warnings.append("phonemes vocabulary file missing")

        return DiffSingerVoicebank(
            id=vb_id,
            name=display_name,
            author=str(char_meta.get("author") or ""),
            root_dir=str(vb_root),
            config_dir=str(config_dir),
            config_path=str(cfg_path),
            acoustic_path=str(acoustic_p or ""),
            phonemes_path=str(phonemes_p or ""),
            languages=languages,
            speakers=speakers,
            speaker_emb_paths=speaker_emb_paths,
            mel_spec=DiffSingerMelSpec.from_config(cfg),
            bundled_vocoder_id=bundled_vocoder_id,
            has_dur=dur_p is not None and dur_p.is_file(),
            has_linguistic=ling_p is not None and ling_p.is_file(),
            has_pitch=pitch_p is not None and pitch_p.is_file(),
            has_variance=var_p is not None and var_p.is_file(),
            dur_path=str(dur_p or ""),
            linguistic_path=str(ling_p or ""),
            pitch_path=str(pitch_p or ""),
            variance_path=str(var_p or ""),
            variance_capabilities=variance_caps,
            module_configs=module_configs,
            raw_config=cfg,
            ready=(acoustic_p is not None and acoustic_p.is_file() and phonemes_p is not None and phonemes_p.is_file()),
            warnings=warnings,
        )

    @staticmethod
    def _watched_voicebank_files(banks: list[DiffSingerVoicebank]) -> tuple[str, ...]:
        paths: list[str] = []
        for b in banks:
            if b.config_path:
                paths.append(b.config_path)
            if b.root_dir:
                root_p = Path(b.root_dir)
                paths.append(str(root_p / "character.yaml"))
                paths.append(str(root_p / "character.txt"))
            for cfg in (b.module_configs or {}).values():
                sub = str((cfg or {}).get("config_path") or "")
                if sub:
                    paths.append(sub)
        return tuple(paths)

    def list_voicebanks(self) -> list[DiffSingerVoicebank]:
        if not self.voicebanks_dir.exists():
            self.invalidate_cache()
            return []
        with self._cache_lock:
            if self._vb_cache is not None:
                cached_sig, cached_list = self._vb_cache
                watched = self._watched_voicebank_files(cached_list)
                sig = self._dir_snapshot(self.voicebanks_dir, watched)
                if sig == cached_sig:
                    return list(cached_list)

        banks: list[DiffSingerVoicebank] = []
        seen_cfgs: set[Path] = set()
        for cfg_path in _find_subbank_configs(self.voicebanks_dir, "dsconfig.yaml"):
            resolved = cfg_path.resolve()
            if resolved in seen_cfgs:
                continue
            # Skip helper predictor subbanks when a primary acoustic dsconfig exists at sibling level
            parent_name = cfg_path.parent.name.lower()
            if parent_name in {"dsdur", "dspitch", "dsvariance"}:
                try:
                    cfg_data = _read_yaml_file(cfg_path)
                except (ValueError, OSError) as exc:
                    logger.warning("Skipping malformed DiffSinger helper subbank config %s: %s", cfg_path, exc)
                    continue
                if not cfg_data.get("acoustic"):
                    continue
            seen_cfgs.add(resolved)
            try:
                banks.append(self._parse_voicebank_config(cfg_path))
            except (ValueError, TypeError, OSError) as exc:
                logger.warning("Skipping malformed DiffSinger voicebank config %s: %s", cfg_path, exc)
                continue
        result = sorted(banks, key=lambda b: b.name.lower())
        watched = self._watched_voicebank_files(result)
        sig = self._dir_snapshot(self.voicebanks_dir, watched)
        with self._cache_lock:
            self._vb_cache = (sig, result)
        return list(result)

    def get_voicebank(self, voicebank_id: str) -> DiffSingerVoicebank:
        target = str(voicebank_id or "").strip()
        for vb in self.list_voicebanks():
            if vb.id == target:
                return vb
        raise KeyError(f"DiffSinger voicebank not found: {voicebank_id}")

    def get_vocoder(self, vocoder_id: str) -> DiffSingerVocoderInfo:
        target = str(vocoder_id or "").strip()
        for voc in self.list_vocoders():
            if voc.id == target:
                return voc
        raise KeyError(f"DiffSinger vocoder not found: {vocoder_id}")

    def resolve_vocoder_for_voicebank(
        self,
        voicebank: DiffSingerVoicebank,
        vocoder_id: str = "",
    ) -> DiffSingerVocoderInfo:
        vocoders = self.list_vocoders()
        if not vocoders:
            raise ValueError(
                "No DiffSinger nsf_hifigan vocoder is installed. Import a compatible .oudep or vocoder.yaml folder."
            )
        requested = str(vocoder_id or "").strip()
        if requested:
            voc = next((v for v in vocoders if v.id == requested), None)
            if voc is None:
                raise KeyError(f"DiffSinger vocoder not found: {requested}")
            ok, reasons = is_vocoder_compatible(voicebank, voc)
            if not ok:
                raise ValueError(f"Vocoder {voc.name} is incompatible with {voicebank.name}: {'; '.join(reasons)}")
            return voc
        if voicebank.bundled_vocoder_id:
            bundled = next((v for v in vocoders if v.id == voicebank.bundled_vocoder_id), None)
            if bundled is not None:
                ok, _ = is_vocoder_compatible(voicebank, bundled)
                if ok:
                    return bundled
        ordered = [v for v in vocoders if v.source == "standalone"] + [v for v in vocoders if v.source != "standalone"]
        for voc in ordered:
            ok, _ = is_vocoder_compatible(voicebank, voc)
            if ok:
                return voc
        raise ValueError(
            f"No installed DiffSinger vocoder matches {voicebank.name} mel settings "
            f"({voicebank.mel_spec.sample_rate}Hz, hop={voicebank.mel_spec.hop_size}, mels={voicebank.mel_spec.num_mel_bins})"
        )

    def select_voicebank(self, voicebank_id: str = "", language: str = "") -> DiffSingerVoicebank:
        banks = [b for b in self.list_voicebanks() if b.ready]
        if not banks:
            raise ValueError(
                "No ready DiffSinger ONNX voicebank is installed. Install one in Setup, or run "
                "`bdf-tool diffsinger catalog` and then `bdf-tool diffsinger install <item_id>` "
                "(MCP: install_diffsinger_catalog_item). SoulX-Singer is only needed to clone a reference voice."
            )
        requested = str(voicebank_id or "").strip()
        if requested:
            vb = next((b for b in banks if b.id == requested), None)
            if vb is None:
                raise KeyError(f"DiffSinger voicebank not found: {requested}")
            return vb
        lang = str(language or "").strip().lower()
        if lang:
            lang_prefix = lang.split("-")[0]
            matched = [b for b in banks if any(code == lang or code.startswith(lang_prefix) for code in b.languages)]
            if matched:
                return matched[0]
        return banks[0]

    def _unique_target_dir(self, parent: Path, base_name: str) -> Path:
        slug = sanitize_filename_component(base_name, fallback="diffsinger-pack", preserve_spaces=False)
        candidate = parent / slug
        if not candidate.exists():
            return candidate
        index = 2
        while (parent / f"{slug}-{index}").exists():
            index += 1
        return parent / f"{slug}-{index}"

    def import_path(
        self,
        source_path: Path | str,
        *,
        kind_hint: str = "auto",
        name_hint: str | None = None,
    ) -> dict[str, Any]:
        raw_src = Path(source_path).expanduser()
        if raw_src.is_symlink():
            raise ValueError("Refusing DiffSinger import: source path cannot be a symlink")
        src = raw_src.resolve()
        if not src.exists():
            raise FileNotFoundError(f"DiffSinger import path not found: {source_path}")
        if src.is_dir():
            resolved_name = _derive_import_name_hint(src, name_hint if name_hint is not None else src.name)
            return self._import_directory(src, name_hint=resolved_name, kind_hint=kind_hint)
        if src.suffix.lower() in {".zip", ".ouvb", ".oudep"}:
            with tempfile.TemporaryDirectory(prefix="bdf-ds-import-") as tmp:
                extract_root = Path(tmp) / "extracted"
                _safe_extract_zip(src, extract_root)
                content_root = _collapse_single_top_dir(extract_root)
                resolved_hint = "vocoder" if src.suffix.lower() == ".oudep" and kind_hint == "auto" else kind_hint
                resolved_name = _derive_import_name_hint(content_root, name_hint if name_hint is not None else src.stem)
                return self._import_directory(content_root, name_hint=resolved_name, kind_hint=resolved_hint)
        raise ValueError(f"Unsupported DiffSinger package format: {src.name} (expected directory, .zip, .ouvb, or .oudep)")

    def import_archive_bytes(self, filename: str, data: bytes, *, kind_hint: str = "auto") -> dict[str, Any]:
        raw_name = str(filename or "package.zip").replace("\\", "/").rsplit("/", 1)[-1].strip() or "package.zip"
        ext = Path(raw_name).suffix.lower()
        if ext not in {".zip", ".ouvb", ".oudep"}:
            raise ValueError("Archive upload must be a .zip, .ouvb, or .oudep file")
        raw_stem = Path(raw_name).stem
        safe_stem = sanitize_filename_component(raw_stem, fallback="package", preserve_spaces=False)
        with tempfile.TemporaryDirectory(prefix="bdf-ds-upload-") as tmp:
            pkg = Path(tmp) / f"{safe_stem}{ext}"
            pkg.write_bytes(data)
            resolved_hint = ("vocoder" if ext == ".oudep" else "auto") if kind_hint == "auto" else kind_hint
            return self.import_path(pkg, kind_hint=resolved_hint, name_hint=raw_stem or safe_stem)

    def _import_directory(self, content_root: Path, *, name_hint: str, kind_hint: str = "auto") -> dict[str, Any]:
        if content_root.is_symlink():
            raise ValueError("Refusing DiffSinger import: source directory cannot be a symlink")
        for walk_root, dir_names, file_names in os.walk(content_root, followlinks=False):
            base = Path(walk_root)
            for entry_name in (*dir_names, *file_names):
                if (base / entry_name).is_symlink():
                    raise ValueError(
                        f"Refusing DiffSinger import containing symlink: {entry_name}"
                    )
        has_ds = bool(_find_subbank_configs(content_root, "dsconfig.yaml"))
        has_voc = bool(_find_subbank_configs(content_root, "vocoder.yaml"))
        if not has_ds and not has_voc:
            raise ValueError("Package contains neither dsconfig.yaml nor vocoder.yaml")

        is_vocoder = kind_hint == "vocoder" or (has_voc and not has_ds)
        target_root = self.vocoders_dir if is_vocoder else self.voicebanks_dir
        dest = self._unique_target_dir(target_root, name_hint)
        src_resolved = content_root.resolve()
        dest_resolved = dest.resolve()
        target_root_resolved = target_root.resolve()
        if (
            dest_resolved == src_resolved
            or dest_resolved.is_relative_to(src_resolved)
            or target_root_resolved == src_resolved
            or target_root_resolved.is_relative_to(src_resolved)
        ):
            raise ValueError(
                "Refusing recursive DiffSinger import: source directory contains or equals the library directory"
            )

        if is_vocoder:
            try:
                shutil.copytree(content_root, dest)
                imported_vocoders = []
                for p in _find_subbank_configs(dest, "vocoder.yaml"):
                    try:
                        info = self._parse_vocoder_config(p, self.vocoders_dir, source="standalone")
                    except (ValueError, TypeError, OSError) as exc:
                        raise ValueError(f"Invalid vocoder config {p.name}: {exc}") from exc
                    if info is not None:
                        imported_vocoders.append(info.to_dict())
                if not imported_vocoders:
                    raise ValueError("Package contains no valid vocoder.yaml configurations")
            except Exception:
                shutil.rmtree(dest, ignore_errors=True)
                self.invalidate_cache()
                raise
            self.invalidate_cache()
            return {
                "kind": "vocoder",
                "install_dir": str(dest),
                "voicebanks": [],
                "vocoders": imported_vocoders,
            }

        try:
            shutil.copytree(content_root, dest)
            vb_list: list[dict[str, Any]] = []
            last_error: Exception | None = None
            for cfg in _find_subbank_configs(dest, "dsconfig.yaml"):
                parent_name = cfg.parent.name.lower()
                if parent_name in {"dsdur", "dspitch", "dsvariance"}:
                    try:
                        sub_data = _read_yaml_file(cfg)
                    except (ValueError, OSError) as exc:
                        raise ValueError(f"Invalid helper subbank config {cfg.name}: {exc}") from exc
                    if not sub_data.get("acoustic"):
                        continue
                try:
                    vb_list.append(self._parse_voicebank_config(cfg).to_dict())
                except (ValueError, TypeError, OSError) as exc:
                    last_error = exc
                    continue
            if not vb_list:
                if last_error is not None:
                    raise ValueError(f"Invalid DiffSinger voicebank config: {last_error}") from last_error
                raise ValueError("Package contains no valid DiffSinger voicebank dsconfig.yaml configurations")
            bundled_vocoders = []
            for p in _find_subbank_configs(dest, "vocoder.yaml"):
                try:
                    voc_info = self._parse_vocoder_config(p, self.voicebanks_dir, source="bundled")
                except (ValueError, TypeError, OSError) as exc:
                    raise ValueError(f"Invalid bundled vocoder config {p.name}: {exc}") from exc
                if voc_info is not None:
                    bundled_vocoders.append(voc_info.to_dict())
        except Exception:
            shutil.rmtree(dest, ignore_errors=True)
            self.invalidate_cache()
            raise
        self.invalidate_cache()
        return {
            "kind": "voicebank",
            "install_dir": str(dest),
            "voicebanks": vb_list,
            "vocoders": bundled_vocoders,
        }

    def delete_voicebank(self, voicebank_id: str) -> bool:
        vb = self.get_voicebank(voicebank_id)
        target = Path(vb.config_dir or vb.root_dir).resolve()
        root_resolved = self.voicebanks_dir.resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError("refusing to delete directory outside DiffSinger voicebanks root") from exc
        if target == root_resolved:
            raise ValueError("refusing to delete DiffSinger voicebanks root directory")
        shutil.rmtree(target)
        parent = target.parent
        while parent != root_resolved and parent.is_relative_to(root_resolved):
            if not parent.exists():
                parent = parent.parent
                continue
            try:
                has_entries = any(parent.iterdir())
            except OSError:
                break
            if (
                has_entries
                or _find_subbank_configs(parent, "dsconfig.yaml")
                or _find_subbank_configs(parent, "vocoder.yaml")
            ):
                break
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
        self.invalidate_cache()
        return True

    def delete_vocoder(self, vocoder_id: str) -> bool:
        voc = self.get_vocoder(vocoder_id)
        if voc.source != "standalone":
            raise ValueError("cannot delete a vocoder bundled inside a voicebank; delete the voicebank instead")
        target = Path(voc.root_dir).resolve()
        root_resolved = self.vocoders_dir.resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError("refusing to delete directory outside DiffSinger vocoders root") from exc
        if target == root_resolved:
            raise ValueError("refusing to delete DiffSinger vocoders root directory")
        shutil.rmtree(target)
        self.invalidate_cache()
        return True
