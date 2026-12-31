"""Curated open-source DiffSinger & GM SoundFont catalog with safe streaming installer."""
from __future__ import annotations

import hashlib
import logging
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bdf_studio.core.desktop_logging import redact_log_text
from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.platform_utils import atomic_replace, sanitize_filename_component
from bdf_studio.core.runtime_diagnostics import _redact_string_paths

logger = logging.getLogger(__name__)


def _sanitize_catalog_error(exc: BaseException) -> str:
    """Return a path- and traceback-redacted error summary safe for API/UI status."""
    summary = redact_log_text(_redact_string_paths(str(exc))).strip()
    if not summary:
        return "Catalog install failed"
    return summary[:500]

_CHUNK_BYTES = 1024 * 256
_DOWNLOAD_TIMEOUT_S = 120.0
_MAX_SF2_BYTES = 512 * 1024 * 1024
_MAX_PACKAGE_BYTES = 2 * 1024 * 1024 * 1024


@dataclass(frozen=True)
class CatalogItem:
    """Declarative metadata for a downloadable third-party open audio asset."""

    id: str
    category: str  # "diffsinger_voicebank" | "diffsinger_vocoder" | "gm_soundfont"
    name: str
    name_zh: str
    version: str
    size_bytes: int
    url: str
    mirror_url: str = ""
    sha256: str = ""
    filename: str = ""
    license: str = ""
    license_url: str = ""
    languages: tuple[str, ...] = ()
    recommended_vocoder_id: str = ""
    notes: str = ""
    notes_zh: str = ""
    match_tokens: tuple[str, ...] = ()

    def to_dict(self, *, installed: bool = False, install_path: str = "", status: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "name": self.name,
            "name_zh": self.name_zh,
            "version": self.version,
            "size_bytes": int(self.size_bytes),
            "url": self.url,
            "mirror_url": self.mirror_url,
            "sha256": self.sha256,
            "filename": self.filename,
            "license": self.license,
            "license_url": self.license_url,
            "languages": list(self.languages),
            "recommended_vocoder_id": self.recommended_vocoder_id,
            "notes": self.notes,
            "notes_zh": self.notes_zh,
            "installed": bool(installed),
            "install_path": install_path,
            "job": status or {"state": "idle", "progress": 0.0, "message": ""},
        }


DIFFSINGER_CATALOG: tuple[CatalogItem, ...] = (
    CatalogItem(
        id="chiaki_v181",
        category="diffsinger_voicebank",
        name="CHiAKi v1.8.1",
        name_zh="CHiAKi v1.8.1",
        version="1.8.1",
        size_bytes=473_000_000,
        url="https://huggingface.co/chiakic/chiaki-diffsinger/resolve/main/Chiaki.zip",
        mirror_url="https://hf-mirror.com/chiakic/chiaki-diffsinger/resolve/main/Chiaki.zip",
        sha256="3fed3be7766f8f5c87be031fa808f74b7fdfa87a5db5fc3577839dcb84668ef8",
        filename="Chiaki.zip",
        license="CHiAKi Community Voicebank Terms (Free Creator Use)",
        license_url="https://chiaki.ch/en/character/chiaki#chiaki-terms",
        languages=("ja", "zh", "en", "yue", "ko", "es", "fr", "de"),
        recommended_vocoder_id="chiaki_vocoder_2026_12_1",
        notes="Multilingual studio female voice (ZH/JA/EN/YUE) with breathiness, tension & gender control.",
        notes_zh="多语种棚录女声（中/日/英/粤），支持气声、张力与性别调节",
        match_tokens=("chiaki", "chiakiv181"),
    ),
    CatalogItem(
        id="qixuan_v270",
        category="diffsinger_voicebank",
        name="Qixuan v2.7.0",
        name_zh="绮萱 Qixuan v2.7.0",
        version="2.7.0",
        size_bytes=420_707_627,
        url="https://github.com/yqzhishen/qixuan-diffsinger/releases/download/v2.7.0/Qixuan_v2.7.0_DiffSinger_OpenUtau.zip",
        mirror_url="",
        sha256="fe8ee7c95883d327a2b7facbbe832a7a53e1344918dc791ca83fc23b08034110",
        filename="Qixuan_v2.7.0_DiffSinger_OpenUtau.zip",
        license="Qixuan Terms of Use (Free Creator & Commercial w/ Attribution)",
        license_url="https://github.com/yqzhishen/qixuan-diffsinger/blob/main/terms_of_use/Terms_of_Use.zh-CN.md",
        languages=("zh", "ja", "en"),
        recommended_vocoder_id="openvpi_pc_nsf_hifigan_2025_02",
        notes="Bright Mandarin-first young female voice (ZH/JA/EN) with neural Air, Falsetto & Gender.",
        notes_zh="中文清亮女声（中/日/英），支持气声、假声与 AI 音高",
        match_tokens=("qixuan", "绮萱"),
    ),
    CatalogItem(
        id="keiro_v170",
        category="diffsinger_voicebank",
        name="Keiro Revenant v170",
        name_zh="Keiro Revenant v170",
        version="170",
        size_bytes=433_349_930,
        url="https://github.com/lunaiproject/lunai_singers/releases/download/170/Keiro_Revenant_v170.zip",
        mirror_url="",
        sha256="a939d699d7d21cf4668a025224eee84cbe201da232968721c38bb6903f51d6cd",
        filename="Keiro_Revenant_v170.zip",
        license="LUNAI Project Terms of Use (Non-Commercial Free w/ Credit)",
        license_url="https://github.com/lunaiproject/lunai_singers",
        languages=("ru", "en", "ja", "zh", "ko", "de", "fr", "es", "it", "pt", "pl", "uk", "ar", "th"),
        recommended_vocoder_id="",
        notes="Multilingual male voice with 10 blendable speaker styles and bundled vocoder.",
        notes_zh="多语种男声，10 音色 VoiceMix，自带声码器",
        match_tokens=("keiro", "keirorevenant"),
    ),
    CatalogItem(
        id="nishiren_v21",
        category="diffsinger_voicebank",
        name="Nishiren DS v2.1",
        name_zh="Nishiren DS v2.1",
        version="2.1",
        size_bytes=623_822_790,
        url="https://github.com/Gardanana/Nishiren-AI-Diffsinger/releases/download/v2.1/Nishiren.Diffsinger.v2.1.zip",
        mirror_url="",
        sha256="138baf89820fc9084fc8b2313cb80b3f6ab0974009e2b3638646d7036f73a5c7",
        filename="Nishiren.Diffsinger.v2.1.zip",
        license="Nishiren Terms of Service (Non-Commercial Free w/ Attribution)",
        license_url="https://github.com/Gardanana/Nishiren-AI-Diffsinger/blob/main/terms-of-service.md",
        languages=("en", "ja", "zh", "ko", "es", "fr", "de", "it", "pt", "ru", "th", "id", "fil"),
        recommended_vocoder_id="",
        notes="Expressive contralto voice with 7 blendable vocal modes and bundled vocoder.",
        notes_zh="女中音，7 音色 VoiceMix，自带声码器",
        match_tokens=("nishiren",),
    ),
    CatalogItem(
        id="chiaki_vocoder_2026_12_1",
        category="diffsinger_vocoder",
        name="CHiAKi NSF-HiFiGAN Vocoder",
        name_zh="CHiAKi 专用声码器",
        version="2026.12.1",
        size_bytes=52_661_227,
        url="https://github.com/chiakich/chiaki-vocoder/releases/download/v2026.12.1/chiaki_vocoder_2026.12.1.oudep",
        mirror_url="",
        sha256="1dbaa89352dc8438522d041c3b48a8b0f4c1e759e48eac71620534f01ca93263",
        filename="chiaki_vocoder_2026.12.1.oudep",
        license="Apache-2.0",
        license_url="https://github.com/chiakich/chiaki-vocoder",
        languages=(),
        notes="44.1 kHz / 128-mel vocoder matching CHiAKi v1.8.1.",
        notes_zh="适配 CHiAKi v1.8.1 的 44.1 kHz 声码器",
        match_tokens=("chiakivocoder",),
    ),
    CatalogItem(
        id="openvpi_pc_nsf_hifigan_2025_02",
        category="diffsinger_vocoder",
        name="OpenVPI PC-NSF-HiFiGAN Vocoder",
        name_zh="OpenVPI 通用可控声码器",
        version="2025.02",
        size_bytes=52_760_610,
        url="https://github.com/openvpi/vocoders/releases/download/pc-nsf-hifigan-44.1k-hop512-128bin-2025.02/pc_nsf_hifigan_44.1k_hop512_128bin_2025.02.oudep",
        mirror_url="",
        sha256="ba7d43142d41f6900c8264b5662ca7125a50feb8760bb8b9615c61a8f5e6902e",
        filename="pc_nsf_hifigan_44.1k_hop512_128bin_2025.02.oudep",
        license="CC BY-NC-SA 4.0",
        license_url="https://github.com/openvpi/vocoders/releases/tag/pc-nsf-hifigan-44.1k-hop512-128bin-2025.02",
        languages=(),
        notes="Pitch-controllable 44.1 kHz NSF-HiFiGAN dependency (.oudep).",
        notes_zh="适配绮萱等 OpenUtau 声库的 44.1 kHz 通用变调声码器",
        match_tokens=("pcnsfhifigan",),
    ),
    CatalogItem(
        id="openvpi_nsf_hifigan_2024_02",
        category="diffsinger_vocoder",
        name="OpenVPI Standard NSF-HiFiGAN Vocoder",
        name_zh="OpenVPI 标准声码器 (2024.02)",
        version="2024.02",
        size_bytes=52_893_206,
        url="https://github.com/openvpi/vocoders/releases/download/nsf-hifigan-44.1k-hop512-128bin-2024.02/nsf_hifigan_44.1k_hop512_128bin_2024.02.oudep",
        mirror_url="",
        sha256="ab949b2a6a85dd638888d03d8e9566fab5bffe18cc5377ec32a8d264d92feee2",
        filename="nsf_hifigan_44.1k_hop512_128bin_2024.02.oudep",
        license="CC BY-NC-SA 4.0",
        license_url="https://github.com/openvpi/vocoders/releases/tag/nsf-hifigan-44.1k-hop512-128bin-2024.02",
        languages=(),
        notes="Classic 44.1 kHz NSF-HiFiGAN vocoder for legacy OpenUtau banks.",
        notes_zh="兼容传统 OpenUtau 声库的经典 44.1 kHz 声码器",
        match_tokens=("nsfhifigan441khop512128bin202402", "nsfhifigan2024"),
    ),
)

SOUNDFONT_CATALOG: tuple[CatalogItem, ...] = (
    CatalogItem(
        id="generaluser_gs_1471",
        category="gm_soundfont",
        name="GeneralUser GS",
        name_zh="GeneralUser GS",
        version="1.471",
        size_bytes=31_281_186,
        url="https://raw.githubusercontent.com/ROCKNIX/generaluser-gs/main/GeneralUser%20GS%20v1.471.sf2",
        mirror_url="",
        sha256="f45b6b4a68b6bf3d792fcbb6d7de24dc701a0f89c5900a21ef3aaece993b839a",
        filename="GeneralUser_GS.sf2",
        license="GeneralUser GS License v2.0",
        license_url="https://schristiancollins.com/generaluser.php",
        notes="Balanced lightweight GM bank for piano, guitar & chord preview.",
        notes_zh="轻量均衡全能 GM 音色库，提升和弦与 MIDI 试听音质",
    ),
    CatalogItem(
        id="fluidr3_gm",
        category="gm_soundfont",
        name="FluidR3 GM",
        name_zh="FluidR3 GM",
        version="3.1",
        size_bytes=148_398_306,
        url="https://github.com/pianobooster/fluid-soundfont/releases/download/v3.1/FluidR3_GM.sf2",
        mirror_url="",
        sha256="74594e8f4250680adf590507a306655a299935343583256f3b722c48a1bc1cb0",
        filename="FluidR3_GM.sf2",
        license="MIT",
        license_url="https://github.com/pianobooster/fluid-soundfont",
        notes="Classic MIT General MIDI SoundFont with full orchestral samples.",
        notes_zh="MIT 协议经典完整 GM 音色库，管弦与原声乐器饱满",
    ),
)

_ALL_CATALOG_ITEMS: dict[str, CatalogItem] = {
    item.id: item for item in (*DIFFSINGER_CATALOG, *SOUNDFONT_CATALOG)
}


def validate_https_download_url(url: str) -> str:
    """Reject non-HTTPS URLs so curated downloads never fall back to plaintext HTTP or file://."""
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError(f"Curated download URL must be a valid HTTPS URL: {url!r}")
    return parsed.geturl()


def validate_soundfont_header(path: Path) -> None:
    """Verify SF2 RIFF/sfbk magic bytes so corrupt HTML error pages cannot be installed as .sf2."""
    with Path(path).open("rb") as handle:
        header = handle.read(16)
    if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"sfbk":
        raise ValueError("Downloaded file is not a valid RIFF/sfbk SoundFont (.sf2)")


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject redirects to non-HTTPS URLs during curated asset downloads."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, str(newurl or ""))
        validate_https_download_url(resolved)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_stream_download(
    url: str,
    dest_path: Path,
    progress_cb: Callable[[int, int | None], None] | None = None,
    *,
    max_retries: int = 3,
) -> None:
    import shutil as _shutil
    import time as _time

    url = validate_https_download_url(url)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
    attempts = max(1, int(max_retries))
    last_exc: Exception | None = None

    for attempt in range(attempts):
        existing_bytes = dest_path.stat().st_size if dest_path.exists() else 0
        headers = {
            "User-Agent": "BDFStudio-CatalogInstaller/1.0 (+https://github.com/LiJiaHua1024/BDF-Studio)",
        }
        if existing_bytes > 0:
            headers["Range"] = f"bytes={existing_bytes}-"
        req = urllib.request.Request(url, headers=headers)
        try:
            with opener.open(req, timeout=_DOWNLOAD_TIMEOUT_S) as resp:
                validate_https_download_url(resp.geturl())
                status = getattr(resp, "status", None) or resp.getcode()
                resuming = existing_bytes > 0 and status == 206
                raw_total = resp.headers.get("Content-Length")
                chunk_len = int(raw_total) if raw_total and raw_total.isdigit() else None
                total = (existing_bytes + chunk_len) if (resuming and chunk_len is not None) else chunk_len
                if chunk_len is not None:
                    free_bytes = _shutil.disk_usage(dest_path.parent).free
                    if free_bytes < chunk_len + 16 * 1024 * 1024:
                        raise OSError(
                            f"Insufficient disk space for download ({free_bytes} bytes free, need at least {chunk_len} bytes)"
                        )
                downloaded = existing_bytes if resuming else 0
                mode = "ab" if resuming else "wb"
                with dest_path.open(mode) as out:
                    while True:
                        chunk = resp.read(_CHUNK_BYTES)
                        if not chunk:
                            break
                        downloaded += len(chunk)
                        if downloaded > _MAX_PACKAGE_BYTES:
                            raise ValueError("Downloaded archive exceeds 2 GiB safety limit")
                        out.write(chunk)
                        if progress_cb is not None:
                            progress_cb(downloaded, total)
                return
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_exc = exc
            if attempt + 1 >= attempts:
                raise
            _time.sleep(min(4.0, 0.5 * (2 ** attempt)))
    if last_exc is not None:
        raise last_exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


@dataclass
class _InstallStatus:
    state: str = "idle"
    progress: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int = 0
    message: str = ""
    error: str = ""
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "progress": round(float(self.progress), 4),
            "downloaded_bytes": int(self.downloaded_bytes),
            "total_bytes": int(self.total_bytes),
            "message": self.message,
            "error": self.error,
        }


class CatalogInstaller:
    """Manage curated open-source DiffSinger & GM SoundFont listing and installation."""

    def __init__(
        self,
        data_dir: Path | str,
        diffsinger_library: DiffSingerLibrary | None = None,
        *,
        downloader: Callable[[str, Path, Callable[[int, int | None], None] | None], None] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.diffsinger_library = diffsinger_library or DiffSingerLibrary(self.data_dir)
        self.soundfonts_dir = self.data_dir / "soundfonts"
        self._downloader = downloader or _default_stream_download
        self._lock = threading.RLock()
        self._statuses: dict[str, _InstallStatus] = {}
        self._active_ids: set[str] = set()

    def _status_for(self, item_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._statuses.get(item_id)
            return entry.to_dict() if entry is not None else _InstallStatus().to_dict()

    def _set_status(self, item_id: str, **updates: Any) -> None:
        with self._lock:
            entry = self._statuses.setdefault(item_id, _InstallStatus())
            for key, value in updates.items():
                setattr(entry, key, value)
            entry.updated_at = time.time()

    def _is_diffsinger_installed(self, item: CatalogItem) -> tuple[bool, str]:
        part_re = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")

        def _norm(value: str) -> str:
            return "".join(ch for ch in str(value or "").lower() if ch.isalnum())

        def _component_keys(value: str) -> set[str]:
            raw = str(value or "").strip()
            if not raw:
                return set()
            keys = {_norm(raw)}
            parts = part_re.findall(raw.lower())
            keys.update(parts)
            for end in range(1, len(parts) + 1):
                keys.add("".join(parts[:end]))
            keys.discard("")
            return keys

        def _relative_leaf_candidates(root_dir: str, base_dir: Path) -> list[str]:
            path = Path(root_dir)
            candidates: list[str] = []
            try:
                rel_parts = path.resolve(strict=False).relative_to(base_dir.resolve(strict=False)).parts
            except ValueError:
                rel_parts = (path.name,)
            for part in rel_parts:
                if part:
                    candidates.append(part)
                    stem_part = Path(part).stem
                    if stem_part and stem_part != part:
                        candidates.append(stem_part)
            return candidates

        stem = Path(item.filename or item.id).stem
        tokens = tuple(dict.fromkeys(t for t in (_norm(item.id), _norm(stem), *(_norm(x) for x in item.match_tokens)) if t))
        if item.category == "diffsinger_voicebank":
            for vb in self.diffsinger_library.list_voicebanks():
                keys: set[str] = set()
                for candidate in (vb.id, vb.name, *_relative_leaf_candidates(vb.root_dir, self.diffsinger_library.voicebanks_dir)):
                    keys.update(_component_keys(candidate))
                if any(tok in keys for tok in tokens):
                    return True, vb.root_dir
        elif item.category == "diffsinger_vocoder":
            for voc in self.diffsinger_library.list_vocoders():
                keys = set()
                for candidate in (voc.id, voc.name, *_relative_leaf_candidates(voc.root_dir, self.diffsinger_library.vocoders_dir)):
                    keys.update(_component_keys(candidate))
                if any(tok in keys for tok in tokens):
                    return True, voc.root_dir
        return False, ""

    def _is_soundfont_installed(self, item: CatalogItem) -> tuple[bool, str]:
        filename = sanitize_filename_component(item.filename or f"{item.id}.sf2")
        candidate = self.soundfonts_dir / filename
        if candidate.is_file() and candidate.stat().st_size > 1024 * 1024:
            return True, str(candidate)
        return False, ""

    def list_diffsinger_catalog(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in DIFFSINGER_CATALOG:
            installed, path = self._is_diffsinger_installed(item)
            out.append(item.to_dict(installed=installed, install_path=path, status=self._status_for(item.id)))
        return out

    def list_soundfont_catalog(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in SOUNDFONT_CATALOG:
            installed, path = self._is_soundfont_installed(item)
            out.append(item.to_dict(installed=installed, install_path=path, status=self._status_for(item.id)))
        return out

    def get_item(self, item_id: str) -> CatalogItem:
        key = str(item_id or "").strip()
        if key not in _ALL_CATALOG_ITEMS:
            raise KeyError(f"Unknown open-catalog item: {key}")
        return _ALL_CATALOG_ITEMS[key]

    def install_item(self, item_id: str, *, use_mirror: bool = False) -> dict[str, Any]:
        item = self.get_item(item_id)
        with self._lock:
            if item.id in self._active_ids:
                raise RuntimeError(f"Download already in progress for catalog item: {item.id}")
            self._active_ids.add(item.id)
            self._set_status(
                item.id,
                state="downloading",
                progress=0.02,
                downloaded_bytes=0,
                total_bytes=int(item.size_bytes),
                message=f"Downloading {item.name}...",
                error="",
            )

        download_url = item.mirror_url if (use_mirror and item.mirror_url) else item.url
        safe_name = sanitize_filename_component(item.filename or f"{item.id}.bin")
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="bdf-catalog-", dir=self.data_dir) as tmpdir:
                part_path = Path(tmpdir) / f"{safe_name}.{uuid.uuid4().hex[:8]}.part"

                def on_progress(downloaded: int, total: int | None) -> None:
                    denom = total if (total and total > 0) else max(1, item.size_bytes)
                    frac = min(0.88, max(0.02, downloaded / float(denom) * 0.88))
                    self._set_status(
                        item.id,
                        state="downloading",
                        progress=frac,
                        downloaded_bytes=downloaded,
                        total_bytes=total or item.size_bytes,
                        message=f"Downloading {item.name} ({downloaded // (1024 * 1024)} MB)...",
                    )

                self._downloader(download_url, part_path, on_progress)
                if not part_path.is_file() or part_path.stat().st_size == 0:
                    raise ValueError("Downloaded catalog asset is empty")

                if item.sha256:
                    self._set_status(item.id, state="verifying", progress=0.90, message="Verifying SHA-256 checksum...")
                    actual = _sha256_file(part_path)
                    if actual != item.sha256.lower():
                        raise ValueError(
                            f"SHA-256 verification failed for {item.id}: expected {item.sha256.lower()}, got {actual}"
                        )

                if item.category == "gm_soundfont":
                    self._set_status(item.id, state="installing", progress=0.94, message="Validating SF2 bank...")
                    if part_path.stat().st_size > _MAX_SF2_BYTES:
                        raise ValueError("SoundFont exceeds 512 MiB limit")
                    validate_soundfont_header(part_path)
                    self.soundfonts_dir.mkdir(parents=True, exist_ok=True)
                    target = self.soundfonts_dir / safe_name
                    staged = self.soundfonts_dir / f".{safe_name}.{uuid.uuid4().hex[:8]}.tmp"
                    shutil.move(str(part_path), str(staged))
                    try:
                        atomic_replace(staged, target)
                    finally:
                        staged.unlink(missing_ok=True)
                    self._set_status(
                        item.id,
                        state="installed",
                        progress=1.0,
                        downloaded_bytes=target.stat().st_size,
                        total_bytes=target.stat().st_size,
                        message=f"Installed {target.name}",
                        error="",
                    )
                    return {
                        "ok": True,
                        "item": item.to_dict(installed=True, install_path=str(target), status=self._status_for(item.id)),
                        "install_path": str(target),
                    }

                # DiffSinger voicebank or vocoder archive
                self._set_status(item.id, state="installing", progress=0.93, message="Extracting and indexing DiffSinger package...")
                archive_path = Path(tmpdir) / safe_name
                atomic_replace(part_path, archive_path)
                kind_hint = "vocoder" if item.category == "diffsinger_vocoder" else "voicebank"
                imported = self.diffsinger_library.import_path(archive_path, kind_hint=kind_hint)
                installed_flag, install_dir = self._is_diffsinger_installed(item)
                if not install_dir:
                    install_dir = str(imported.get("install_dir") or "")
                self._set_status(
                    item.id,
                    state="installed",
                    progress=1.0,
                    message=f"Installed {item.name}",
                    error="",
                )
                return {
                    "ok": True,
                    "item": item.to_dict(installed=installed_flag or True, install_path=install_dir, status=self._status_for(item.id)),
                    "imported": imported,
                }
        except Exception as exc:
            logger.exception("Catalog install failed for %s", item.id)
            safe_error = _sanitize_catalog_error(exc)
            self._set_status(item.id, state="error", message=safe_error, error=safe_error)
            raise
        finally:
            with self._lock:
                self._active_ids.discard(item.id)
