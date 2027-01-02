"""Non-blocking release update checker, mirror racer, and resumable multi-part downloader."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from bdf_studio import __version__

GITHUB_REPO = "LiJiaHua1024/BDF-Studio"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
LATEST_JSON_GITHUB_URL = f"https://github.com/{GITHUB_REPO}/releases/latest/download/latest.json"
LATEST_JSON_JSDELIVR_URL = f"https://testingcf.jsdelivr.net/gh/{GITHUB_REPO}@release-meta/latest.json"
MIRRORS_JSON_JSDELIVR_URL = f"https://testingcf.jsdelivr.net/gh/{GITHUB_REPO}@release-meta/mirrors.json"
MIRRORS_JSON_GITHUB_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/release-meta/mirrors.json"
WINDOWS_SETUP_ASSET_NAME = "BDFStudio-Setup-x64.exe"
SHA256SUMS_ASSET_NAME = "SHA256SUMS.txt"

USER_AGENT = f"BDFStudio/{__version__} update-check"
_ALLOWED_RELEASE_HOSTS = frozenset({
    "api.github.com",
    "github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "testingcf.jsdelivr.net",
    "fastly.jsdelivr.net",
    "cdn.jsdelivr.net",
})
_TRUSTED_ASSET_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "huggingface.co",
    "hf-mirror.com",
})
_DEFAULT_MIRROR_TEMPLATES: tuple[str, ...] = (
    "https://gh-proxy.org/{url}",
    "https://gh-proxy.com/{url}",
    "https://gh.geekertao.top/{url}",
    "https://ghfile.geekertao.top/{url}",
    "https://gh.ddlc.top/{url}",
    "https://ghproxy.net/{url}",
)
MAX_RELEASE_RESPONSE_BYTES = 512 * 1024
MAX_MIRRORS_RESPONSE_BYTES = 64 * 1024
_MAX_RELEASE_REDIRECTS = 6
_AUTO_CHECK_COOLDOWN_SECONDS = 30 * 60.0
_DISK_SPACE_BUFFER_BYTES = 256 * 1024 * 1024
_PROBE_BYTES = 64 * 1024
_PROBE_TIMEOUT_SECONDS = 3.0
_DOWNLOAD_CHUNK_BYTES = 128 * 1024
_DOWNLOAD_PROGRESS_INTERVAL_SECONDS = 0.25
_DOWNLOAD_STATE_FLUSH_SECONDS = 1.0
_MAX_PART_RETRIES = 3
_STALE_PART_MAX_AGE_SECONDS = 7 * 24 * 3600

_V_SEMVER_RE = re.compile(r"(?:^|[^0-9A-Za-z])v(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?")
_SEMVER_RE = re.compile(r"(?:^|[^0-9.])v?(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?")
_VERSION_RE = re.compile(r"(?:^|[^0-9])v(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?|^(\d+)$")
_PRERELEASE_TOKEN_RE = re.compile(r"(\d+|[A-Za-z]+)")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_CACHED_EXE_VERSION_RE = re.compile(r"^BDFStudio-(.+)-Setup-x64\.exe$", re.IGNORECASE)


def _parse_prerelease_key(raw: str | None) -> tuple[int, tuple[tuple[int, int | str], ...]]:
    text = str(raw or "").strip().lower()
    if not text:
        return (1, ())
    tokens: list[tuple[int, int | str]] = []
    for part in text.split("."):
        for tok in _PRERELEASE_TOKEN_RE.findall(part):
            if tok.isdigit():
                tokens.append((0, int(tok)))
            else:
                tokens.append((1, tok))
    return (0, tuple(tokens))


def _version_sort_key(value: str) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]] | None:
    text = str(value or "").strip()
    v_match = _V_SEMVER_RE.search(text)
    if v_match:
        pre_flag, pre_tokens = _parse_prerelease_key(v_match.group(4))
        return (int(v_match.group(1)), int(v_match.group(2)), int(v_match.group(3) or 0), pre_flag, pre_tokens)
    match = _SEMVER_RE.search(text)
    if match:
        pre_flag, pre_tokens = _parse_prerelease_key(match.group(4))
        return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0), pre_flag, pre_tokens)
    fallback = _VERSION_RE.search(text)
    if not fallback:
        return None
    if fallback.group(5) is not None:
        return (int(fallback.group(5)), 0, 0, 1, ())
    pre_flag, pre_tokens = _parse_prerelease_key(fallback.group(4))
    return (int(fallback.group(1) or 0), int(fallback.group(2) or 0), int(fallback.group(3) or 0), pre_flag, pre_tokens)


def parse_version(value: str) -> tuple[int, int, int] | None:
    key = _version_sort_key(value)
    if key is None:
        return None
    return (key[0], key[1], key[2])


def version_is_newer(latest: str, current: str) -> bool:
    latest_key = _version_sort_key(latest)
    current_key = _version_sort_key(current)
    return latest_key is not None and current_key is not None and latest_key > current_key


def _is_prerelease_tag(value: str) -> bool:
    key = _version_sort_key(value)
    return key is not None and key[3] == 0


def _validate_release_url(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host not in _ALLOWED_RELEASE_HOSTS:
        raise ValueError(f"untrusted GitHub release URL host: {host or '<empty>'}")
    return str(url).strip()


def _validate_asset_url(url: str) -> str | None:
    cleaned = str(url or "").strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host not in _TRUSTED_ASSET_HOSTS:
        return None
    return cleaned


def _validate_https_url(url: str) -> str | None:
    cleaned = str(url or "").strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not host or host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return None
    return cleaned


@contextmanager
def _stream_validated_get(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    max_redirects: int = _MAX_RELEASE_REDIRECTS,
) -> Iterator[httpx.Response]:
    """Stream a GET request with manual redirect validation so redirects never downgrade to HTTP or hit loopback."""
    current_url = str(url or "").strip()
    if not current_url:
        raise ValueError("Untrusted download URL")
    initial_parsed = urlparse(current_url)
    initial_host = (initial_parsed.hostname or "").lower()
    is_local_test_origin = (
        initial_parsed.scheme.lower() == "http"
        and initial_host in {"127.0.0.1", "localhost", "::1"}
    )
    if not is_local_test_origin:
        validated = _validate_https_url(current_url)
        if not validated:
            raise ValueError("Untrusted download URL")
        current_url = validated
    for _ in range(max_redirects + 1):
        with client.stream("GET", current_url, headers=headers) as resp:
            if resp.status_code in {301, 302, 303, 307, 308}:
                location = resp.headers.get("location")
                if not location:
                    raise ValueError("HTTP redirect missing Location header")
                resolved = urljoin(current_url, location)
                if is_local_test_origin:
                    rp = urlparse(resolved)
                    if rp.scheme.lower() != "http" or (rp.hostname or "").lower() != initial_host or rp.port != initial_parsed.port:
                        raise ValueError("Untrusted redirect target URL")
                    current_url = resolved
                else:
                    next_url = _validate_https_url(resolved)
                    if not next_url:
                        raise ValueError("Untrusted redirect target URL")
                    current_url = next_url
                continue
            yield resp
            return
    raise ValueError("Download exceeded maximum redirects")


def _sanitize_html_release_url(raw_url: str | None) -> str:
    html_url = str(raw_url or "").strip() or GITHUB_RELEASES_PAGE
    parsed_url = urlparse(html_url)
    if (
        parsed_url.scheme == "https"
        and parsed_url.netloc.lower() == "github.com"
        and (
            parsed_url.path == f"/{GITHUB_REPO}/releases"
            or parsed_url.path.startswith(f"/{GITHUB_REPO}/releases/")
        )
    ):
        return html_url
    return GITHUB_RELEASES_PAGE


def _normalize_sha256(raw: str | None) -> str | None:
    text = str(raw or "").strip().lower()
    return text if _SHA256_RE.match(text) else None


def _parse_sha256sums(text: str, target_filename: str) -> str | None:
    for line in str(text or "").splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        parts = cleaned.split(None, 1)
        if len(parts) != 2:
            continue
        digest = _normalize_sha256(parts[0])
        name = parts[1].lstrip("*").strip()
        if digest and (name == target_filename or name.endswith(f"/{target_filename}")):
            return digest
    return None


def _compute_file_sha256(path: Path, *, cancel_event: threading.Event | None = None) -> str | None:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return None
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    if cancel_event is not None and cancel_event.is_set():
        return None
    return digest.hexdigest().lower()


def _detect_can_auto_install() -> bool:
    if os.name != "nt":
        return False
    mode = str(os.environ.get("BDF_STUDIO_INSTALL_MODE") or "").strip().lower()
    return mode in {"windows_inno", "windows_nsis"}


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.{threading.get_ident()}.tmp")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp.write_text(encoded, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _fetch_bounded_bytes(
    url: str,
    timeout: float,
    *,
    max_bytes: int,
    headers: dict[str, str] | None = None,
    validate_fn: Callable[[str], str] = _validate_release_url,
) -> tuple[int, dict[str, str], bytes]:
    current_url = validate_fn(url)
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=True) as client:
        for _ in range(_MAX_RELEASE_REDIRECTS + 1):
            with client.stream("GET", current_url, headers=req_headers) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("HTTP redirect missing Location header")
                    current_url = validate_fn(urljoin(current_url, location))
                    continue
                if response.status_code == 304:
                    return (304, {k.lower(): v for k, v in response.headers.items()}, b"")
                response.raise_for_status()
                chunks = bytearray()
                for chunk in response.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > max_bytes:
                        raise ValueError("GitHub Releases API response exceeded size limit")
                return (
                    int(response.status_code),
                    {k.lower(): v for k, v in response.headers.items()},
                    bytes(chunks),
                )
    raise ValueError("GitHub Releases API exceeded maximum redirects")


def default_release_fetch(url: str, timeout: float) -> dict[str, Any]:
    _status, _headers, raw = _fetch_bounded_bytes(
        url,
        timeout,
        max_bytes=MAX_RELEASE_RESPONSE_BYTES,
        headers={"Accept": "application/vnd.github+json"},
    )
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("GitHub Releases API returned a non-object payload")
    return payload


def _fetch_latest_metadata_multi(
    *,
    api_url: str,
    timeout: float,
    use_china_mirror: bool,
    etag_cache: dict[str, tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    """Fetch latest release metadata via latest.json dual-channel, falling back to GitHub API."""
    errors: list[str] = []
    if api_url == GITHUB_RELEASES_API:
        json_urls = (
            [LATEST_JSON_JSDELIVR_URL, LATEST_JSON_GITHUB_URL]
            if use_china_mirror
            else [LATEST_JSON_GITHUB_URL, LATEST_JSON_JSDELIVR_URL]
        )
        for url in json_urls:
            try:
                _status, _hdrs, raw = _fetch_bounded_bytes(
                    url,
                    timeout,
                    max_bytes=MAX_RELEASE_RESPONSE_BYTES,
                    headers={"Accept": "application/json"},
                )
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict) and (parsed.get("version") or parsed.get("tag_name")):
                    # Validate schema and prerelease/draft constraints before accepting this channel.
                    _extract_release_record(parsed)
                    parsed.setdefault("_source", url)
                    return parsed
            except Exception as exc:
                errors.append(f"{url}: {exc}")

    # Fallback: GitHub Releases API with ETag caching so unchanged polls cost 0 rate-limit quota.
    req_headers = {"Accept": "application/vnd.github+json"}
    cached = etag_cache.get(api_url)
    if cached and cached[0]:
        req_headers["If-None-Match"] = cached[0]
    try:
        status, hdrs, raw = _fetch_bounded_bytes(
            api_url,
            timeout,
            max_bytes=MAX_RELEASE_RESPONSE_BYTES,
            headers=req_headers,
        )
        if status == 304 and cached is not None:
            return dict(cached[1])
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("GitHub Releases API returned a non-object payload")
        # Best-effort fetch SHA256SUMS.txt BEFORE caching ETag snapshot so 304 hits preserve checksums.
        assets = payload.get("assets")
        if isinstance(assets, list):
            for asset in assets:
                if not isinstance(asset, dict):
                    continue
                if str(asset.get("name") or "").strip() == SHA256SUMS_ASSET_NAME:
                    sums_url = _validate_asset_url(str(asset.get("browser_download_url") or ""))
                    if sums_url:
                        try:
                            _s, _h, sums_raw = _fetch_bounded_bytes(
                                sums_url,
                                min(timeout, 5.0),
                                max_bytes=64 * 1024,
                            )
                            payload["_sha256sums_text"] = sums_raw.decode("utf-8", errors="replace")
                        except Exception:
                            pass
                    break
        etag = hdrs.get("etag")
        if etag:
            etag_cache[api_url] = (etag, dict(payload))
        return payload
    except Exception as exc:
        errors.append(f"{api_url}: {exc}")
        raise RuntimeError("; ".join(errors[:2])) from exc


def _extract_release_record(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize either latest.json or GitHub Releases API payload into a single shape."""
    if payload.get("draft") is True or payload.get("prerelease") is True:
        raise ValueError("Latest release is marked as draft or prerelease")

    tag_name = str(payload.get("tag_name") or payload.get("version") or payload.get("name") or "").strip()
    latest_version = parse_version(tag_name)
    if latest_version is None:
        raise ValueError("GitHub latest release did not contain a numeric tag")
    if _is_prerelease_tag(tag_name):
        raise ValueError("Latest release is a prerelease tag")

    latest_text = ".".join(str(part) for part in latest_version)
    if not tag_name.lower().startswith("v") and tag_name == latest_text:
        tag_name = f"v{latest_text}"

    html_url = _sanitize_html_release_url(payload.get("html_url"))
    published_at = str(payload.get("published_at") or "").strip() or None
    notes = str(payload.get("notes") if payload.get("notes") is not None else payload.get("body") or "").strip()

    asset_name: str | None = None
    asset_url: str | None = None
    asset_size: int | None = None
    asset_sha256: str | None = None
    extra_mirror_urls: list[str] = []

    assets_field = payload.get("assets")
    if isinstance(assets_field, dict):
        win = assets_field.get("windows_inno") or assets_field.get("windows_nsis")
        if isinstance(win, dict):
            cand_name = str(win.get("name") or WINDOWS_SETUP_ASSET_NAME).strip()
            if _SAFE_FILENAME_RE.match(cand_name):
                asset_name = cand_name
            asset_url = _validate_asset_url(str(win.get("url") or ""))
            raw_size = win.get("size")
            if isinstance(raw_size, (int, float)) and int(raw_size) > 0:
                asset_size = int(raw_size)
            asset_sha256 = _normalize_sha256(win.get("sha256"))
            mirrors_raw = win.get("mirror_urls")
            if isinstance(mirrors_raw, list):
                for item in mirrors_raw:
                    valid = _validate_https_url(str(item or ""))
                    if valid and valid not in extra_mirror_urls:
                        extra_mirror_urls.append(valid)
    elif isinstance(assets_field, list):
        sums_text = str(payload.get("_sha256sums_text") or "")
        for item in assets_field:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if name == WINDOWS_SETUP_ASSET_NAME or name.lower().endswith("-setup.exe"):
                if _SAFE_FILENAME_RE.match(name):
                    asset_name = name
                asset_url = _validate_asset_url(str(item.get("browser_download_url") or ""))
                raw_size = item.get("size")
                if isinstance(raw_size, (int, float)) and int(raw_size) > 0:
                    asset_size = int(raw_size)
                if sums_text and asset_name:
                    asset_sha256 = _parse_sha256sums(sums_text, asset_name)
                break

    return {
        "latest_version": latest_text,
        "tag_name": tag_name,
        "html_url": html_url,
        "published_at": published_at,
        "release_notes": notes,
        "asset_name": asset_name,
        "asset_url": asset_url,
        "asset_size": asset_size,
        "asset_sha256": asset_sha256,
        "asset_mirror_urls": extra_mirror_urls,
    }


def fetch_mirror_templates(timeout: float = 4.0) -> list[str]:
    """Fetch dynamic GitHub proxy templates from release-meta/mirrors.json with safe fallback."""
    for url in (MIRRORS_JSON_JSDELIVR_URL, MIRRORS_JSON_GITHUB_URL):
        try:
            _status, _hdrs, raw = _fetch_bounded_bytes(
                url,
                timeout,
                max_bytes=MAX_MIRRORS_RESPONSE_BYTES,
                headers={"Accept": "application/json"},
            )
            payload = json.loads(raw.decode("utf-8"))
            if isinstance(payload, dict):
                raw_list = payload.get("github_proxies") or payload.get("mirrors") or []
                if isinstance(raw_list, list):
                    valid: list[str] = []
                    for entry in raw_list:
                        tmpl = str(entry.get("template") if isinstance(entry, dict) else entry or "").strip()
                        if "{url}" not in tmpl:
                            continue
                        sample = _validate_https_url(tmpl.replace("{url}", "https://github.com/example/file.exe"))
                        if sample and tmpl not in valid:
                            valid.append(tmpl)
                    if valid:
                        return valid
        except Exception:
            continue
    return list(_DEFAULT_MIRROR_TEMPLATES)


def build_candidate_download_urls(
    official_url: str,
    *,
    mirror_templates: list[str] | None = None,
    direct_mirror_urls: list[str] | None = None,
    prefer_mirrors: bool = False,
) -> list[dict[str, str]]:
    """Build ordered unique candidate download sources (official + dynamic mirrors)."""
    seen: set[str] = set()
    official_entries: list[dict[str, str]] = []
    mirror_entries: list[dict[str, str]] = []

    def _add(target: list[dict[str, str]], url: str, label: str, kind: str) -> None:
        valid = _validate_https_url(url)
        if not valid or valid in seen:
            return
        seen.add(valid)
        target.append({"url": valid, "label": label, "kind": kind})

    _add(official_entries, official_url, "GitHub", "official")

    for url in direct_mirror_urls or []:
        host = urlparse(url).hostname or "mirror"
        _add(mirror_entries, url, host, "mirror")

    for tmpl in mirror_templates or []:
        if "{url}" not in tmpl:
            continue
        expanded = tmpl.replace("{url}", official_url)
        host = urlparse(expanded).hostname or "mirror"
        _add(mirror_entries, expanded, host, "mirror")

    if prefer_mirrors:
        return mirror_entries + official_entries
    return official_entries + mirror_entries


_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)


def _parse_content_range(header_value: str | None) -> tuple[int, int, int | None] | None:
    text = str(header_value or "").strip()
    match = _CONTENT_RANGE_RE.match(text)
    if not match:
        return None
    start = int(match.group(1))
    end = int(match.group(2))
    total_raw = match.group(3)
    total = int(total_raw) if total_raw.isdigit() and int(total_raw) > 0 else None
    if start > end or (total is not None and end >= total):
        return None
    return (start, end, total)


def _parse_content_range_total(header_value: str | None) -> int | None:
    parsed = _parse_content_range(header_value)
    if parsed is not None:
        return parsed[2]
    text = str(header_value or "").strip()
    if "/" not in text:
        return None
    tail = text.rsplit("/", 1)[-1].strip()
    return int(tail) if tail.isdigit() and int(tail) > 0 else None


def _probe_single_source(
    candidate: dict[str, str],
    *,
    timeout: float = _PROBE_TIMEOUT_SECONDS,
    require_mz: bool = True,
    expected_size: int = 0,
    stop_event: threading.Event | None = None,
) -> dict[str, Any] | None:
    """Probe one candidate URL with a tiny ranged GET to verify reachability, PE header, size, and speed."""
    if stop_event is not None and stop_event.is_set():
        return None
    url = candidate["url"]
    started = time.monotonic()
    try:
        headers = {
            "User-Agent": USER_AGENT,
            "Range": f"bytes=0-{_PROBE_BYTES - 1}",
        }
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=True) as client:
            with _stream_validated_get(client, url, headers=headers) as resp:
                if resp.status_code not in {200, 206}:
                    return None
                ctype = str(resp.headers.get("content-type") or "").lower()
                if "text/html" in ctype or "application/json" in ctype:
                    return None
                cr = _parse_content_range(resp.headers.get("content-range")) if resp.status_code == 206 else None
                if resp.status_code == 206 and (cr is None or cr[0] != 0):
                    return None
                buf = bytearray()
                for chunk in resp.iter_bytes(chunk_size=16 * 1024):
                    if stop_event is not None and stop_event.is_set():
                        return None
                    buf.extend(chunk)
                    if len(buf) >= _PROBE_BYTES or (time.monotonic() - started) > timeout:
                        break
                if len(buf) < 2:
                    return None
                if require_mz and bytes(buf[:2]) != b"MZ":
                    return None
                elapsed = max(0.01, time.monotonic() - started)
                supports_range = resp.status_code == 206 and cr is not None and cr[0] == 0
                total_size = cr[2] if cr is not None else _parse_content_range_total(resp.headers.get("content-range"))
                if total_size is None and resp.status_code == 200:
                    cl = str(resp.headers.get("content-length") or "").strip()
                    if cl.isdigit() and int(cl) > 0:
                        total_size = int(cl)
                if expected_size > 0 and total_size is not None and total_size != expected_size:
                    return None
                return {
                    # Keep the original URL so retries/redirects re-resolve fresh signed CDN URLs.
                    "url": url,
                    "origin_url": url,
                    "label": candidate["label"],
                    "kind": candidate["kind"],
                    "supports_range": supports_range,
                    "total_size": total_size,
                    "speed_bps": len(buf) / elapsed,
                    "latency_s": elapsed,
                }
    except Exception:
        return None


def race_download_sources(
    candidates: list[dict[str, str]],
    *,
    timeout: float = _PROBE_TIMEOUT_SECONDS,
    require_mz: bool = True,
    probe_fn: Callable[[dict[str, str]], dict[str, Any] | None] | None = None,
    expected_size: int = 0,
    stop_event: threading.Event | None = None,
) -> list[dict[str, Any]]:
    """Concurrently probe candidate sources and return valid ones ordered fastest-first."""
    if not candidates or (stop_event is not None and stop_event.is_set()):
        return []
    fn = probe_fn or (
        lambda c: _probe_single_source(
            c,
            timeout=timeout,
            require_mz=require_mz,
            expected_size=expected_size,
            stop_event=stop_event,
        )
    )
    # Schedule official sources alongside top mirrors so slow proxies cannot starve direct GitHub.
    official = [cand for cand in candidates if cand.get("kind") == "official"]
    others = [cand for cand in candidates if cand.get("kind") != "official"]
    scheduled = official + others
    results: list[dict[str, Any]] = []
    max_workers = min(12, len(scheduled))
    pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="bdf-upd-probe")
    try:
        futures = [pool.submit(fn, cand) for cand in scheduled]
        try:
            for fut in as_completed(futures, timeout=timeout + 1.5):
                if stop_event is not None and stop_event.is_set():
                    break
                try:
                    res = fut.result()
                    if res is not None:
                        results.append(res)
                except Exception:
                    continue
        except TimeoutError:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    results.sort(key=lambda item: float(item.get("speed_bps") or 0.0), reverse=True)
    return results


def _default_download_state() -> dict[str, Any]:
    return {
        "status": "idle",  # idle | probing | downloading | paused | verifying | ready | error
        "version": None,
        "file_name": None,
        "file_path": None,
        "expected_sha256": None,
        "downloaded_bytes": 0,
        "total_bytes": 0,
        "speed_bps": 0.0,
        "eta_seconds": None,
        "threads": 0,
        "active_source": None,
        "error_code": None,
        "error": None,
        "required_bytes": None,
        "available_bytes": None,
    }


class GitHubUpdateChecker:
    """Thread-safe update checker, mirror racer, and resumable multi-part installer downloader."""

    def __init__(
        self,
        *,
        current_version: str = __version__,
        api_url: str = GITHUB_RELEASES_API,
        fetcher: Callable[[str, float], dict[str, Any]] | None = None,
        timeout_seconds: float = 6.0,
        cache_seconds: float = 300.0,
        data_dir: Path | None = None,
        event_bus: Any | None = None,
        can_auto_install: bool | None = None,
        mirror_fetcher: Callable[[float], list[str]] | None = None,
        source_prober: Callable[[dict[str, str]], dict[str, Any] | None] | None = None,
    ) -> None:
        self.current_version = current_version
        self.api_url = api_url
        self._custom_fetcher = fetcher
        self.fetcher = fetcher or default_release_fetch
        self.timeout_seconds = max(0.5, float(timeout_seconds))
        self.cache_seconds = max(0.0, float(cache_seconds))
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.updates_dir = (self.data_dir / "updates") if self.data_dir is not None else None
        self.cache_dir = (self.updates_dir / "cache") if self.updates_dir is not None else None
        self.settings_path = (self.updates_dir / "settings.json") if self.updates_dir is not None else None
        self.event_bus = event_bus
        self._can_auto_install_override = can_auto_install
        self._mirror_fetcher = mirror_fetcher or fetch_mirror_templates
        self._source_prober = source_prober
        self._etag_cache: dict[str, tuple[str, dict[str, Any]]] = {}

        self._lock = threading.RLock()
        self._pause_event = threading.Event()
        self._cancel_event = threading.Event()
        self._download_thread: threading.Thread | None = None
        self._download_generation: int = 0

        persisted = self._load_settings()
        self._settings: dict[str, Any] = {
            "auto_check": bool(persisted.get("auto_check", True)),
            "ignored_version": str(persisted.get("ignored_version") or "").strip() or None,
            "last_checked_at": float(persisted["last_checked_at"]) if isinstance(persisted.get("last_checked_at"), (int, float)) else None,
            "pending_reopen_project_id": str(persisted.get("pending_reopen_project_id") or "").strip() or None,
        }

        self._state: dict[str, Any] = {
            "status": "idle",
            "current_version": current_version,
            "latest_version": None,
            "tag_name": None,
            "html_url": None,
            "published_at": None,
            "release_notes": None,
            "asset_name": None,
            "asset_url": None,
            "asset_size": None,
            "asset_sha256": None,
            "asset_mirror_urls": [],
            "checked_at": None,
            "error": None,
        }
        self._download: dict[str, Any] = _default_download_state()

        if self.cache_dir is not None:
            self.cleanup_stale_cache()

    def _can_auto_install(self) -> bool:
        if self._can_auto_install_override is not None:
            return bool(self._can_auto_install_override)
        return _detect_can_auto_install()

    def _load_settings(self) -> dict[str, Any]:
        if self.settings_path is None or not self.settings_path.exists():
            return {}
        try:
            parsed = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def _save_settings(self) -> None:
        if self.settings_path is None:
            return
        try:
            _atomic_write_json(self.settings_path, dict(self._settings))
        except Exception:
            pass

    def _publish_update_event(self) -> None:
        if self.event_bus is None:
            return
        try:
            self.event_bus.publish("system_update", self.status())
        except Exception:
            pass

    def cleanup_stale_cache(self) -> int:
        """Delete installers for current/older versions and abandoned partial files."""
        if self.cache_dir is None or not self.cache_dir.exists():
            return 0
        removed = 0
        now = time.time()
        try:
            for entry in list(self.cache_dir.iterdir()):
                if not entry.is_file():
                    continue
                name = entry.name
                match = _CACHED_EXE_VERSION_RE.match(name)
                if match:
                    ver = match.group(1)
                    if not version_is_newer(ver, self.current_version):
                        try:
                            entry.unlink()
                            removed += 1
                        except OSError:
                            pass
                    continue
                if name.endswith(".part") or name.endswith(".state.json") or name.endswith(".tmp"):
                    try:
                        age = now - entry.stat().st_mtime
                        if age > _STALE_PART_MAX_AGE_SECONDS:
                            entry.unlink()
                            removed += 1
                    except OSError:
                        pass
        except OSError:
            pass
        return removed

    def _is_version_ignored(self, latest_version: str | None) -> bool:
        ignored = self._settings.get("ignored_version")
        if not ignored or not latest_version:
            return False
        return str(ignored).lstrip("vV").strip() == str(latest_version).lstrip("vV").strip()

    def status(self) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._state)
            snap.pop("asset_mirror_urls", None)
            snap["current_version"] = self.current_version
            snap["auto_check"] = bool(self._settings.get("auto_check", True))
            snap["ignored_version"] = self._settings.get("ignored_version")
            snap["is_ignored"] = self._is_version_ignored(snap.get("latest_version"))
            snap["last_checked_at"] = self._settings.get("last_checked_at")
            snap["can_auto_install"] = self._can_auto_install()
            snap["cache_dir"] = str(self.cache_dir) if self.cache_dir is not None else None
            dl = dict(self._download)
            dl["file_path"] = None  # Avoid leaking raw filesystem path unless explicitly prepared.
            dl.pop("expected_sha256", None)
            dl["has_cached_installer"] = bool(
                self._download.get("status") == "ready"
                and self._download.get("file_path")
                and Path(str(self._download["file_path"])).is_file()
            )
            snap["download"] = dl
            return snap

    def update_preferences(
        self,
        *,
        auto_check: bool | None = None,
        ignored_version: str | None = ...,  # type: ignore[assignment]
        pending_reopen_project_id: str | None = ...,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        with self._lock:
            changed = False
            if auto_check is not None:
                self._settings["auto_check"] = bool(auto_check)
                changed = True
            if ignored_version is not ...:
                cleaned = str(ignored_version or "").strip().lstrip("vV") or None
                self._settings["ignored_version"] = cleaned
                changed = True
            if pending_reopen_project_id is not ...:
                raw_pid = str(pending_reopen_project_id or "").strip()
                self._settings["pending_reopen_project_id"] = raw_pid if raw_pid and _SAFE_PROJECT_ID_RE.match(raw_pid) else None
                changed = True
            if changed:
                self._save_settings()
        if changed:
            self._publish_update_event()
        return self.status()

    def consume_pending_reopen_project(self) -> str | None:
        with self._lock:
            pid = self._settings.get("pending_reopen_project_id")
            if pid:
                self._settings["pending_reopen_project_id"] = None
                self._save_settings()
                return str(pid)
            return None

    def start(
        self,
        *,
        force: bool = False,
        auto: bool = False,
        use_china_mirror: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if auto and not bool(self._settings.get("auto_check", True)):
                return self.status()
            status = self._state.get("status")
            checked_at = float(self._state.get("checked_at") or 0.0)
            fresh = checked_at > 0 and (time.time() - checked_at < self.cache_seconds)
            if status == "checking" or (fresh and not force):
                return self.status()
            if auto and not force:
                persisted_last = float(self._settings.get("last_checked_at") or 0.0)
                if persisted_last > 0 and (time.time() - persisted_last < _AUTO_CHECK_COOLDOWN_SECONDS):
                    return self.status()
            self._state.update({
                "status": "checking",
                "error": None,
            })
        self._publish_update_event()
        thread = threading.Thread(
            target=self._run_check,
            kwargs={"use_china_mirror": bool(use_china_mirror)},
            daemon=True,
            name="bdf-studio-update-check",
        )
        thread.start()
        return self.status()

    def _finish_check(self, updates: dict[str, Any], *, record_persisted_time: bool = False) -> None:
        now = time.time()
        with self._lock:
            dl_status = self._download.get("status")
            has_preserved_download = dl_status in {"probing", "downloading", "paused", "verifying", "ready"}
            if (
                updates.get("status") == "unavailable"
                and has_preserved_download
                and self._state.get("latest_version")
            ):
                # Keep discovered release metadata & SHA-256 intact so an offline check failure
                # never wipes out an in-progress or already-verified update installer.
                self._state["status"] = "update_available"
                self._state["checked_at"] = now
                self._state["current_version"] = self.current_version
                self._state["error"] = updates.get("error")
            else:
                self._state.update(updates)
                self._state["checked_at"] = now
                self._state["current_version"] = self.current_version
                if record_persisted_time:
                    self._settings["last_checked_at"] = now
                    self._save_settings()

            latest = self._state.get("latest_version")
            sha = _normalize_sha256(self._state.get("asset_sha256"))
            # If a newer release supersedes an idle/ready/paused/error download for an older version,
            # reset download state instead of mismatching the new SHA-256 against the old file.
            if (
                self._state.get("status") == "update_available"
                and latest
                and self._download.get("version")
                and str(self._download.get("version")) != str(latest)
                and self._download.get("status") in {"ready", "paused", "error"}
            ):
                self._download = _default_download_state()

            # If the discovered version is already cached and verified on disk, restore ready state.
            # Require a valid SHA-256 from release metadata so unverified files are never promoted.
            if (
                self._state.get("status") == "update_available"
                and latest
                and sha
                and self._download.get("status") == "idle"
                and self.cache_dir is not None
            ):
                ready_path = self._ready_installer_path(str(latest))
                if ready_path is not None and ready_path.is_file():
                    try:
                        if _compute_file_sha256(ready_path) == sha:
                            size = ready_path.stat().st_size
                            self._download.update({
                                "status": "ready",
                                "version": str(latest),
                                "file_name": ready_path.name,
                                "file_path": str(ready_path),
                                "expected_sha256": sha,
                                "downloaded_bytes": size,
                                "total_bytes": size,
                                "speed_bps": 0.0,
                                "eta_seconds": 0,
                                "error_code": None,
                                "error": None,
                            })
                    except OSError:
                        pass
        self._publish_update_event()

    def _run_check(self, *, use_china_mirror: bool = False) -> None:
        try:
            if self._custom_fetcher is not None:
                payload = self._custom_fetcher(self.api_url, self.timeout_seconds)
            else:
                payload = _fetch_latest_metadata_multi(
                    api_url=self.api_url,
                    timeout=self.timeout_seconds,
                    use_china_mirror=use_china_mirror,
                    etag_cache=self._etag_cache,
                )
            record = _extract_release_record(payload)
            newer = version_is_newer(record["tag_name"], self.current_version)
            self._finish_check(
                {
                    "status": "update_available" if newer else "current",
                    "latest_version": record["latest_version"],
                    "tag_name": record["tag_name"],
                    "html_url": record["html_url"],
                    "published_at": record["published_at"],
                    "release_notes": record["release_notes"],
                    "asset_name": record["asset_name"],
                    "asset_url": record["asset_url"],
                    "asset_size": record["asset_size"],
                    "asset_sha256": record["asset_sha256"],
                    "asset_mirror_urls": record["asset_mirror_urls"],
                    "error": None,
                },
                record_persisted_time=True,
            )
        except Exception as exc:
            self._finish_check({
                "status": "unavailable",
                "latest_version": None,
                "tag_name": None,
                "html_url": None,
                "published_at": None,
                "release_notes": None,
                "asset_name": None,
                "asset_url": None,
                "asset_size": None,
                "asset_sha256": None,
                "asset_mirror_urls": [],
                "error": str(exc)[:240],
            })

    def _ready_installer_path(self, version: str) -> Path | None:
        if self.cache_dir is None:
            return None
        safe_ver = re.sub(r"[^0-9A-Za-z._-]", "", str(version or "").lstrip("vV"))
        if not safe_ver:
            return None
        return self.cache_dir / f"BDFStudio-{safe_ver}-Setup-x64.exe"

    def _part_paths(self, version: str) -> tuple[Path, Path]:
        assert self.cache_dir is not None
        safe_ver = re.sub(r"[^0-9A-Za-z._-]", "", str(version or "").lstrip("vV"))
        part_path = self.cache_dir / f"BDFStudio-{safe_ver}-Setup-x64.exe.part"
        state_path = self.cache_dir / f"BDFStudio-{safe_ver}-Setup-x64.exe.state.json"
        return part_path, state_path

    def start_download(self, *, use_china_mirror: bool = False) -> dict[str, Any]:
        with self._lock:
            if not self._can_auto_install():
                raise RuntimeError("In-app installer download is only available on the Windows installed edition")
            if self.cache_dir is None:
                raise RuntimeError("Update cache directory is not configured")
            if self._state.get("status") != "update_available":
                raise RuntimeError("No newer version is available to download")
            asset_url = str(self._state.get("asset_url") or "").strip()
            latest_version = str(self._state.get("latest_version") or "").strip()
            expected_sha = _normalize_sha256(self._state.get("asset_sha256"))
            if not asset_url or not latest_version:
                raise RuntimeError("Release metadata is missing the Windows installer download URL")
            if not expected_sha:
                raise RuntimeError("Release metadata is missing the installer SHA-256 checksum")
            if self._download.get("status") in {"probing", "downloading", "verifying"}:
                if self._pause_event.is_set() and not self._cancel_event.is_set():
                    self._pause_event.clear()
                return self.status()

            self._pause_event.clear()
            self._cancel_event.clear()
            self._download_generation += 1
            generation = self._download_generation
            expected_size = int(self._state.get("asset_size") or 0)
            self._download = {
                **_default_download_state(),
                "status": "probing",
                "version": latest_version,
                "file_name": self._state.get("asset_name") or WINDOWS_SETUP_ASSET_NAME,
                "expected_sha256": expected_sha,
                "total_bytes": expected_size,
            }
            direct_mirrors = list(self._state.get("asset_mirror_urls") or [])

        self._publish_update_event()
        worker = threading.Thread(
            target=self._run_download,
            kwargs={
                "generation": generation,
                "version": latest_version,
                "official_url": asset_url,
                "expected_size": expected_size,
                "expected_sha256": expected_sha,
                "direct_mirrors": direct_mirrors,
                "use_china_mirror": bool(use_china_mirror),
            },
            daemon=True,
            name="bdf-studio-update-download",
        )
        with self._lock:
            self._download_thread = worker
        worker.start()
        return self.status()

    def pause_download(self) -> dict[str, Any]:
        with self._lock:
            if self._download.get("status") in {"probing", "downloading"}:
                self._pause_event.set()
        return self.status()

    def cancel_download(self) -> dict[str, Any]:
        with self._lock:
            version = self._download.get("version") or self._state.get("latest_version")
            active = self._download.get("status") in {"probing", "downloading", "verifying"}
            if active:
                self._cancel_event.set()
                self._pause_event.set()
            else:
                self._download_generation += 1
                self._cleanup_download_files(str(version) if version else None)
                self._download = _default_download_state()
        self._publish_update_event()
        return self.status()

    def _cleanup_download_files(self, version: str | None) -> None:
        if not version or self.cache_dir is None:
            return
        part_path, state_path = self._part_paths(version)
        for p in (part_path, state_path):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass

    def _set_download_error(
        self,
        error_code: str,
        message: str,
        *,
        generation: int | None = None,
        required_bytes: int | None = None,
        available_bytes: int | None = None,
    ) -> None:
        with self._lock:
            if generation is not None and generation != self._download_generation:
                return
            self._download.update({
                "status": "error",
                "speed_bps": 0.0,
                "eta_seconds": None,
                "error_code": error_code,
                "error": message[:240],
                "required_bytes": required_bytes,
                "available_bytes": available_bytes,
            })
        self._publish_update_event()

    def _abort_canceled_download(self, version: str, generation: int) -> None:
        self._cleanup_download_files(version)
        with self._lock:
            if generation != self._download_generation:
                return
            self._download = _default_download_state()
        self._publish_update_event()

    def _replace_with_retry(self, src: Path, dst: Path) -> None:
        last_err: OSError | None = None
        for attempt in range(5):
            try:
                os.replace(src, dst)
                return
            except OSError as exc:
                last_err = exc
                if attempt < 4:
                    time.sleep(0.2 * (attempt + 1))
        assert last_err is not None
        raise last_err

    def _run_download(
        self,
        *,
        generation: int,
        version: str,
        official_url: str,
        expected_size: int,
        expected_sha256: str,
        direct_mirrors: list[str],
        use_china_mirror: bool,
    ) -> None:
        assert self.cache_dir is not None
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            ready_path = self._ready_installer_path(version)
            assert ready_path is not None
            if ready_path.is_file():
                try:
                    cached_sha = _compute_file_sha256(ready_path, cancel_event=self._cancel_event)
                    if self._cancel_event.is_set():
                        self._abort_canceled_download(version, generation)
                        return
                    if cached_sha == expected_sha256:
                        size = ready_path.stat().st_size
                        with self._lock:
                            if generation != self._download_generation:
                                return
                            self._download.update({
                                "status": "ready",
                                "version": version,
                                "file_name": ready_path.name,
                                "file_path": str(ready_path),
                                "expected_sha256": expected_sha256,
                                "downloaded_bytes": size,
                                "total_bytes": size,
                                "speed_bps": 0.0,
                                "eta_seconds": 0,
                                "error_code": None,
                                "error": None,
                            })
                        self._publish_update_event()
                        return
                    ready_path.unlink(missing_ok=True)
                except OSError:
                    pass

            if self._cancel_event.is_set():
                self._abort_canceled_download(version, generation)
                return

            # 1. Fetch mirror templates and race all candidate sources locally.
            templates = self._mirror_fetcher(3.5)
            if self._cancel_event.is_set():
                self._abort_canceled_download(version, generation)
                return
            candidates = build_candidate_download_urls(
                official_url,
                mirror_templates=templates,
                direct_mirror_urls=direct_mirrors,
                prefer_mirrors=use_china_mirror,
            )
            ranked = race_download_sources(
                candidates,
                timeout=_PROBE_TIMEOUT_SECONDS,
                require_mz=True,
                probe_fn=self._source_prober,
                expected_size=expected_size,
                stop_event=self._pause_event,
            )
            # Check cancel BEFORE checking empty ranked results so canceling during offline probing
            # returns cleanly to idle instead of surfacing a false "Download interrupted" error.
            if self._cancel_event.is_set():
                self._abort_canceled_download(version, generation)
                return

            if self._pause_event.is_set():
                with self._lock:
                    if generation != self._download_generation:
                        return
                    self._download.update({"status": "paused", "speed_bps": 0.0, "eta_seconds": None})
                self._publish_update_event()
                return

            if not ranked:
                self._set_download_error("network_error", "No reachable download source responded", generation=generation)
                return

            primary = ranked[0]
            # Prefer authoritative release metadata size over proxy headers; fall back only if absent.
            total_bytes = expected_size if expected_size > 0 else int(primary.get("total_size") or 0)
            if total_bytes <= 0:
                self._set_download_error("network_error", "Unable to determine installer size", generation=generation)
                return

            # 2. Disk space preflight check.
            part_path, state_path = self._part_paths(version)
            existing_disk_bytes = part_path.stat().st_size if part_path.is_file() else 0
            remaining_on_disk = max(0, total_bytes - existing_disk_bytes)
            required_bytes = remaining_on_disk + _DISK_SPACE_BUFFER_BYTES
            free_bytes = shutil.disk_usage(self.cache_dir).free
            if free_bytes < required_bytes:
                self._set_download_error(
                    "insufficient_disk_space",
                    f"Insufficient disk space: need {required_bytes} bytes, {free_bytes} bytes free",
                    generation=generation,
                    required_bytes=required_bytes,
                    available_bytes=free_bytes,
                )
                return

            # 3. Prepare or resume segment table.
            supports_range = bool(primary.get("supports_range"))
            segments = self._load_or_init_segments(
                part_path=part_path,
                state_path=state_path,
                version=version,
                total_bytes=total_bytes,
                expected_sha256=expected_sha256,
                supports_range=supports_range,
            )

            initial_done = sum(seg["offset"] - seg["start"] for seg in segments)
            with self._lock:
                if generation != self._download_generation:
                    return
                self._download.update({
                    "status": "downloading",
                    "version": version,
                    "downloaded_bytes": initial_done,
                    "total_bytes": total_bytes,
                    "threads": len(segments),
                    "active_source": primary["label"],
                    "error_code": None,
                    "error": None,
                })
            self._publish_update_event()

            # 4. Run multi-part (or single-stream fallback) download with source failover.
            ok = self._download_segments(
                generation=generation,
                part_path=part_path,
                state_path=state_path,
                version=version,
                total_bytes=total_bytes,
                expected_sha256=expected_sha256,
                segments=segments,
                ranked_sources=ranked,
            )
            if self._cancel_event.is_set():
                self._abort_canceled_download(version, generation)
                return
            if self._pause_event.is_set():
                self._persist_segments(state_path, version, total_bytes, expected_sha256, segments)
                with self._lock:
                    if generation != self._download_generation:
                        return
                    self._download.update({"status": "paused", "speed_bps": 0.0, "eta_seconds": None})
                self._publish_update_event()
                return
            if not ok:
                self._persist_segments(state_path, version, total_bytes, expected_sha256, segments)
                self._set_download_error("network_error", "Download interrupted; progress saved for resume", generation=generation)
                return

            # 5. Mandatory SHA-256 verification before promoting to ready.
            with self._lock:
                if generation != self._download_generation:
                    return
                self._download.update({
                    "status": "verifying",
                    "downloaded_bytes": total_bytes,
                    "total_bytes": total_bytes,
                    "speed_bps": 0.0,
                    "eta_seconds": 0,
                })
            self._publish_update_event()

            actual_sha = _compute_file_sha256(part_path, cancel_event=self._cancel_event)
            if self._cancel_event.is_set() or actual_sha is None:
                self._abort_canceled_download(version, generation)
                return
            if actual_sha != expected_sha256:
                self._cleanup_download_files(version)
                self._set_download_error(
                    "checksum_mismatch",
                    "Installer SHA-256 mismatch; corrupted file removed",
                    generation=generation,
                )
                return

            if self._cancel_event.is_set():
                self._abort_canceled_download(version, generation)
                return

            self._replace_with_retry(part_path, ready_path)
            try:
                state_path.unlink(missing_ok=True)
            except OSError:
                pass

            with self._lock:
                if generation != self._download_generation:
                    return
                self._download.update({
                    "status": "ready",
                    "version": version,
                    "file_name": ready_path.name,
                    "file_path": str(ready_path),
                    "expected_sha256": expected_sha256,
                    "downloaded_bytes": total_bytes,
                    "total_bytes": total_bytes,
                    "speed_bps": 0.0,
                    "eta_seconds": 0,
                    "error_code": None,
                    "error": None,
                })
            self._publish_update_event()
        except OSError as exc:
            if self._cancel_event.is_set():
                self._abort_canceled_download(version, generation)
                return
            if exc.errno == errno.ENOSPC:
                free_bytes = shutil.disk_usage(self.cache_dir).free if self.cache_dir.exists() else 0
                self._set_download_error(
                    "insufficient_disk_space",
                    str(exc)[:240] or "Insufficient disk space",
                    generation=generation,
                    required_bytes=expected_size + _DISK_SPACE_BUFFER_BYTES if expected_size > 0 else None,
                    available_bytes=free_bytes,
                )
            else:
                self._set_download_error("io_error", str(exc)[:240] or "Failed to write update installer to cache", generation=generation)
        except Exception as exc:
            if self._cancel_event.is_set():
                self._abort_canceled_download(version, generation)
                return
            self._set_download_error("network_error", str(exc)[:240] or "Update download failed", generation=generation)

    def _load_or_init_segments(
        self,
        *,
        part_path: Path,
        state_path: Path,
        version: str,
        total_bytes: int,
        expected_sha256: str,
        supports_range: bool,
    ) -> list[dict[str, int]]:
        if supports_range and part_path.is_file() and state_path.is_file():
            try:
                saved = json.loads(state_path.read_text(encoding="utf-8"))
                if (
                    isinstance(saved, dict)
                    and saved.get("version") == version
                    and int(saved.get("total_bytes") or 0) == total_bytes
                    and saved.get("sha256") == expected_sha256
                    and isinstance(saved.get("segments"), list)
                    and len(saved["segments"]) >= 1
                    and part_path.stat().st_size == total_bytes
                ):
                    restored: list[dict[str, int]] = []
                    for seg in saved["segments"]:
                        s = int(seg["start"])
                        e = int(seg["end"])
                        o = int(seg["offset"])
                        if 0 <= s <= o <= e + 1 and e < total_bytes:
                            restored.append({"start": s, "end": e, "offset": o})
                    if len(restored) == len(saved["segments"]):
                        return restored
            except Exception:
                pass

        # Create fresh segment plan and pre-allocate file if ranged.
        num_parts = 1
        if supports_range and total_bytes >= 8 * 1024 * 1024:
            num_parts = 6 if total_bytes >= 100 * 1024 * 1024 else 4

        segments: list[dict[str, int]] = []
        chunk = total_bytes // num_parts
        for idx in range(num_parts):
            start = idx * chunk
            end = (total_bytes - 1) if idx == num_parts - 1 else (start + chunk - 1)
            segments.append({"start": start, "end": end, "offset": start})

        with part_path.open("wb") as handle:
            if supports_range and total_bytes > 0:
                handle.seek(total_bytes - 1)
                handle.write(b"\x00")
        self._persist_segments(state_path, version, total_bytes, expected_sha256, segments)
        return segments

    def _persist_segments(
        self,
        state_path: Path,
        version: str,
        total_bytes: int,
        expected_sha256: str,
        segments: list[dict[str, int]],
    ) -> None:
        try:
            _atomic_write_json(
                state_path,
                {
                    "version": version,
                    "total_bytes": total_bytes,
                    "sha256": expected_sha256,
                    "segments": [dict(seg) for seg in segments],
                    "updated_at": time.time(),
                },
            )
        except Exception:
            pass

    def _download_segments(
        self,
        *,
        generation: int,
        part_path: Path,
        state_path: Path,
        version: str,
        total_bytes: int,
        expected_sha256: str,
        segments: list[dict[str, int]],
        ranked_sources: list[dict[str, Any]],
    ) -> bool:
        seg_lock = threading.Lock()
        range_sources = [src for src in ranked_sources if src.get("supports_range")]
        source_index = [0]
        last_publish = [time.monotonic()]
        last_flush = [time.monotonic()]
        speed_window: list[tuple[float, int]] = []

        def _current_range_source() -> dict[str, Any]:
            with seg_lock:
                idx = min(source_index[0], len(range_sources) - 1)
                return range_sources[idx]

        def _advance_range_source(failed_url: str) -> None:
            with seg_lock:
                if source_index[0] + 1 < len(range_sources) and range_sources[source_index[0]]["url"] == failed_url:
                    source_index[0] += 1
                    new_label = range_sources[source_index[0]]["label"]
                    with self._lock:
                        if generation == self._download_generation:
                            self._download["active_source"] = new_label

        def _record_bytes(delta: int, active_segments: list[dict[str, int]] = segments) -> None:
            now = time.monotonic()
            should_publish = False
            should_flush = False
            with seg_lock:
                speed_window.append((now, delta))
                cutoff = now - 2.0
                while speed_window and speed_window[0][0] < cutoff:
                    speed_window.pop(0)
                done = sum(seg["offset"] - seg["start"] for seg in active_segments)
                win_bytes = sum(item[1] for item in speed_window)
                win_span = max(0.25, now - speed_window[0][0]) if speed_window else 1.0
                speed = win_bytes / win_span
                if now - last_publish[0] >= _DOWNLOAD_PROGRESS_INTERVAL_SECONDS:
                    last_publish[0] = now
                    should_publish = True
                if now - last_flush[0] >= _DOWNLOAD_STATE_FLUSH_SECONDS:
                    last_flush[0] = now
                    should_flush = True
            if should_flush:
                with seg_lock:
                    seg_copy = [dict(seg) for seg in active_segments]
                self._persist_segments(state_path, version, total_bytes, expected_sha256, seg_copy)
            if should_publish:
                remaining_bytes = max(0, total_bytes - done)
                eta = int(remaining_bytes / speed) if speed > 1024 else None
                with self._lock:
                    if generation == self._download_generation:
                        self._download["downloaded_bytes"] = min(total_bytes, done)
                        self._download["speed_bps"] = round(speed, 1)
                        self._download["eta_seconds"] = eta
                self._publish_update_event()

        def _run_single_stream(sources: list[dict[str, Any]]) -> bool:
            single_segments = [{"start": 0, "end": max(0, total_bytes - 1), "offset": 0}]
            seg = single_segments[0]
            with self._lock:
                if generation == self._download_generation:
                    self._download["threads"] = 1
            for src in sources:
                if self._pause_event.is_set() or self._cancel_event.is_set():
                    return False
                try:
                    with seg_lock:
                        speed_window.clear()
                        seg["offset"] = 0
                    with self._lock:
                        if generation == self._download_generation:
                            self._download["active_source"] = src["label"]
                            self._download["downloaded_bytes"] = 0
                            self._download["speed_bps"] = 0.0
                            self._download["eta_seconds"] = None
                    with httpx.Client(
                        timeout=httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0),
                        follow_redirects=False,
                        trust_env=True,
                    ) as client:
                        with _stream_validated_get(client, src["url"], headers={"User-Agent": USER_AGENT}) as resp:
                            resp.raise_for_status()
                            ctype = str(resp.headers.get("content-type") or "").lower()
                            if "text/html" in ctype or "application/json" in ctype:
                                raise RuntimeError(f"Unexpected content type: {ctype}")
                            with part_path.open("wb") as out:
                                for chunk in resp.iter_bytes(chunk_size=_DOWNLOAD_CHUNK_BYTES):
                                    if self._pause_event.is_set() or self._cancel_event.is_set():
                                        return False
                                    if not chunk:
                                        continue
                                    remaining = total_bytes - seg["offset"]
                                    if remaining <= 0:
                                        break
                                    data = chunk[:remaining]
                                    out.write(data)
                                    out.flush()
                                    seg["offset"] += len(data)
                                    _record_bytes(len(data), single_segments)
                                    if seg["offset"] >= total_bytes:
                                        break
                    if seg["offset"] == total_bytes:
                        segments[:] = single_segments
                        return True
                except Exception:
                    continue
            return False

        if not range_sources or (len(segments) == 1 and not ranked_sources[0].get("supports_range")):
            return _run_single_stream(ranked_sources)

        def _worker(seg: dict[str, int]) -> bool:
            attempts = 0
            max_attempts = _MAX_PART_RETRIES * max(1, len(range_sources))
            while attempts < max_attempts:
                if self._pause_event.is_set() or self._cancel_event.is_set():
                    return False
                with seg_lock:
                    offset = seg["offset"]
                    end = seg["end"]
                if offset > end:
                    return True
                src = _current_range_source()
                attempts += 1
                try:
                    headers = {
                        "User-Agent": USER_AGENT,
                        "Range": f"bytes={offset}-{end}",
                    }
                    with httpx.Client(
                        timeout=httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0),
                        follow_redirects=False,
                        trust_env=True,
                    ) as client:
                        with _stream_validated_get(client, src["url"], headers=headers) as resp:
                            if resp.status_code != 206:
                                raise RuntimeError(f"Expected HTTP 206, got {resp.status_code}")
                            ctype = str(resp.headers.get("content-type") or "").lower()
                            if "text/html" in ctype or "application/json" in ctype:
                                raise RuntimeError(f"Unexpected content type: {ctype}")
                            cr = _parse_content_range(resp.headers.get("content-range"))
                            if cr is None or cr[0] != offset:
                                raise RuntimeError(f"Unexpected Content-Range for offset {offset}")
                            with part_path.open("r+b") as out:
                                out.seek(offset)
                                pos = offset
                                for chunk in resp.iter_bytes(chunk_size=_DOWNLOAD_CHUNK_BYTES):
                                    if self._pause_event.is_set() or self._cancel_event.is_set():
                                        return False
                                    if not chunk:
                                        continue
                                    remaining = (end - pos) + 1
                                    if remaining <= 0:
                                        break
                                    data = chunk[:remaining]
                                    out.write(data)
                                    out.flush()
                                    pos += len(data)
                                    with seg_lock:
                                        seg["offset"] = pos
                                    _record_bytes(len(data))
                    with seg_lock:
                        if seg["offset"] > end:
                            return True
                    raise RuntimeError("Truncated HTTP 206 range response")
                except Exception:
                    if attempts % _MAX_PART_RETRIES == 0:
                        _advance_range_source(src["url"])
                    time.sleep(min(2.0, 0.4 * (attempts % _MAX_PART_RETRIES + 1)))
            return False

        with ThreadPoolExecutor(max_workers=len(segments), thread_name_prefix="bdf-upd-part") as pool:
            futs = [pool.submit(_worker, seg) for seg in segments]
            results = [fut.result() for fut in futs]
        if all(results):
            return True
        if self._pause_event.is_set() or self._cancel_event.is_set():
            return False
        # All ranged attempts failed; fall back to single-stream download on non-range (or remaining) sources.
        fallback_sources = [src for src in ranked_sources if not src.get("supports_range")]
        if fallback_sources:
            return _run_single_stream(fallback_sources)
        return False

    def prepare_install(self, *, reopen_project_id: str | None = None) -> dict[str, Any]:
        """Re-verify the cached installer SHA-256 and return its path for Tauri launch."""
        with self._lock:
            if not self._can_auto_install():
                raise RuntimeError("Automatic installer launch is only supported on the Windows installed edition")
            if self._download.get("status") != "ready" or not self._download.get("file_path"):
                raise RuntimeError("No verified update installer is ready")
            installer_path = Path(str(self._download["file_path"])).resolve()
            version = str(self._download.get("version") or self._state.get("latest_version") or "")
            expected_sha = _normalize_sha256(self._download.get("expected_sha256"))
            if not expected_sha and version and version == str(self._state.get("latest_version") or ""):
                expected_sha = _normalize_sha256(self._state.get("asset_sha256"))
            if not expected_sha:
                raise RuntimeError("Release metadata is missing the installer SHA-256 checksum")
            if self.cache_dir is None:
                raise RuntimeError("Update cache directory is unavailable")
            cache_root = self.cache_dir.resolve()
            try:
                installer_path.relative_to(cache_root)
            except ValueError as exc:
                raise RuntimeError("Installer path is outside the update cache directory") from exc
            if not installer_path.is_file():
                self._download = _default_download_state()
                raise RuntimeError("Cached installer file no longer exists")
            if _compute_file_sha256(installer_path) != expected_sha:
                try:
                    installer_path.unlink(missing_ok=True)
                except OSError:
                    pass
                self._set_download_error("checksum_mismatch", "Installer SHA-256 verification failed before launch")
                raise RuntimeError("Installer SHA-256 verification failed before launch")
            cleaned_pid = str(reopen_project_id or "").strip()
            self._settings["pending_reopen_project_id"] = (
                cleaned_pid if cleaned_pid and _SAFE_PROJECT_ID_RE.match(cleaned_pid) else None
            )
            self._save_settings()
            return {
                "ok": True,
                "version": version,
                "installer_path": str(installer_path),
                "cache_dir": str(cache_root),
                "args": [
                    "/SILENT",
                    "/SUPPRESSMSGBOXES",
                    "/NORESTART",
                    "/CLOSEAPPLICATIONS",
                    "/FORCECLOSEAPPLICATIONS",
                    "/BDF_AUTOSTART",
                ],
            }
