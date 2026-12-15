"""Curated open-source DiffSinger & GM SoundFont catalog with safe streaming installer."""
from __future__ import annotations

import hashlib
import logging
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

from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.platform_utils import atomic_replace, sanitize_filename_component

logger = logging.getLogger(__name__)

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
        name="CHiAKi (OpenUtau DiffSinger ONNX)",
        name_zh="CHiAKi 多语种开源声库 (DiffSinger ONNX)",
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
        notes="Multilingual OpenUtau DiffSinger ONNX bank with neural breathiness, tension, and gender/formant conditioning.",
        notes_zh="支持中/日/英/粤等多语种的高清棚录风格 OpenUtau DiffSinger ONNX 声库，内置真神经气声、张力与共振峰调节通道。",
    ),
    CatalogItem(
        id="chiaki_vocoder_2026_12_1",
        category="diffsinger_vocoder",
        name="CHiAKi NSF-HiFiGAN Vocoder",
        name_zh="CHiAKi 专用 NSF-HiFiGAN 声码器",
        version="2026.12.1",
        size_bytes=52_800_000,
        url="https://github.com/chiakich/chiaki-vocoder/releases/download/v2026.12.1/chiaki_vocoder_2026.12.1.oudep",
        mirror_url="",
        sha256="",
        filename="chiaki_vocoder_2026.12.1.oudep",
        license="OpenVPI / Community Vocoder License",
        license_url="https://github.com/chiakich/chiaki-vocoder",
        languages=(),
        notes="44.1 kHz / 512-hop / 128-mel vocoder matching CHiAKi v1.8.1.",
        notes_zh="匹配 CHiAKi v1.8.1 的 44.1 kHz / 128-mel 高保真歌声声码器。",
    ),
    CatalogItem(
        id="openvpi_pc_nsf_hifigan_2025_02",
        category="diffsinger_vocoder",
        name="OpenVPI PC-NSF-HiFiGAN Vocoder",
        name_zh="OpenVPI 通用可控 NSF-HiFiGAN 声码器",
        version="2025.02",
        size_bytes=52_760_610,
        url="https://github.com/openvpi/vocoders/releases/download/pc-nsf-hifigan-44.1k-hop512-128bin-2025.02/pc_nsf_hifigan_44.1k_hop512_128bin_2025.02.oudep",
        mirror_url="",
        sha256="",
        filename="pc_nsf_hifigan_44.1k_hop512_128bin_2025.02.oudep",
        license="Apache-2.0",
        license_url="https://github.com/openvpi/vocoders",
        languages=(),
        notes="Pitch-controllable 44.1 kHz universal NSF-HiFiGAN dependency (.oudep).",
        notes_zh="Apache-2.0 协议的 44.1 kHz 通用变调可控 NSF-HiFiGAN 声码器（适配多数 OpenUtau 声库）。",
    ),
    CatalogItem(
        id="openvpi_nsf_hifigan_2024_02",
        category="diffsinger_vocoder",
        name="OpenVPI Standard NSF-HiFiGAN Vocoder",
        name_zh="OpenVPI 标准 NSF-HiFiGAN 声码器 (2024.02)",
        version="2024.02",
        size_bytes=52_893_206,
        url="https://github.com/openvpi/vocoders/releases/download/nsf-hifigan-44.1k-hop512-128bin-2024.02/nsf_hifigan_44.1k_hop512_128bin_2024.02.oudep",
        mirror_url="",
        sha256="",
        filename="nsf_hifigan_44.1k_hop512_128bin_2024.02.oudep",
        license="Apache-2.0",
        license_url="https://github.com/openvpi/vocoders",
        languages=(),
        notes="Classic 44.1 kHz / 128-bin NSF-HiFiGAN vocoder for legacy OpenUtau banks.",
        notes_zh="Apache-2.0 协议的经典 44.1 kHz NSF-HiFiGAN 声码器（兼容传统 OpenUtau 声库）。",
    ),
)

SOUNDFONT_CATALOG: tuple[CatalogItem, ...] = (
    CatalogItem(
        id="generaluser_gs_1471",
        category="gm_soundfont",
        name="GeneralUser GS SoundFont",
        name_zh="GeneralUser GS 轻量全能 GM 音色库 (~30 MB)",
        version="1.471",
        size_bytes=31_281_186,
        url="https://raw.githubusercontent.com/ROCKNIX/generaluser-gs/main/GeneralUser%20GS%20v1.471.sf2",
        mirror_url="",
        sha256="",
        filename="GeneralUser_GS.sf2",
        license="GeneralUser GS License v2.0",
        license_url="https://schristiancollins.com/generaluser.php",
        notes="Balanced, lightweight 128-instrument General MIDI bank for realistic chord/piano/accompaniment preview.",
        notes_zh="体积小、音色均衡的自然钢琴/弦乐/吉他全套 GM 音色库，可显著提升和弦轨与 MIDI 默认试听音质。",
    ),
    CatalogItem(
        id="fluidr3_gm",
        category="gm_soundfont",
        name="FluidR3 GM SoundFont",
        name_zh="FluidR3 GM 高品质标准音色库 (~141 MB)",
        version="3.1",
        size_bytes=148_398_306,
        url="https://github.com/pianobooster/fluid-soundfont/releases/download/v3.1/FluidR3_GM.sf2",
        mirror_url="",
        sha256="",
        filename="FluidR3_GM.sf2",
        license="MIT",
        license_url="https://github.com/pianobooster/fluid-soundfont",
        notes="Classic MIT-licensed General MIDI SoundFont with rich orchestral & acoustic samples.",
        notes_zh="MIT 协议经典完整 GM 采样音色库，管弦与原声乐器表现更饱满。",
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


def _default_stream_download(
    url: str,
    dest_path: Path,
    progress_cb: Callable[[int, int | None], None] | None = None,
) -> None:
    url = validate_https_download_url(url)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "BDFStudio-CatalogInstaller/1.0 (+https://github.com/LiJiaHua1024/OpenACE)",
        },
    )
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(req, timeout=_DOWNLOAD_TIMEOUT_S) as resp:
        raw_total = resp.headers.get("Content-Length")
        total = int(raw_total) if raw_total and raw_total.isdigit() else None
        downloaded = 0
        with dest_path.open("wb") as out:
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
        stem = Path(item.filename or item.id).stem.lower()
        name_l = item.name.lower()
        if item.category == "diffsinger_voicebank":
            for vb in self.diffsinger_library.list_voicebanks():
                if item.id in vb.id.lower() or stem in vb.name.lower() or "chiaki" in name_l and "chiaki" in vb.name.lower():
                    return True, vb.root_dir
        elif item.category == "diffsinger_vocoder":
            for voc in self.diffsinger_library.list_vocoders():
                voc_key = f"{voc.id} {voc.name} {voc.root_dir}".lower()
                if item.id.replace("_", "") in voc_key.replace("_", "").replace("-", "") or stem.replace("_", "").replace("-", "") in voc_key.replace("_", "").replace("-", ""):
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
            logger.warning("Catalog install failed for %s: %s", item.id, exc)
            self._set_status(item.id, state="error", message=str(exc), error=str(exc))
            raise
        finally:
            with self._lock:
                self._active_ids.discard(item.id)
