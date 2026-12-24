"""Non-blocking GitHub release update checks."""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx

from bdf_studio import __version__

GITHUB_RELEASES_API = "https://api.github.com/repos/LiJiaHua1024/BDF-Studio/releases/latest"
GITHUB_RELEASES_PAGE = "https://github.com/LiJiaHua1024/BDF-Studio/releases"
USER_AGENT = f"BDFStudio/{__version__} update-check"
_ALLOWED_RELEASE_HOSTS = frozenset({"api.github.com", "github.com"})
MAX_RELEASE_RESPONSE_BYTES = 256 * 1024
_MAX_RELEASE_REDIRECTS = 5
_V_SEMVER_RE = re.compile(r"(?:^|[^0-9A-Za-z])v(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?")
_SEMVER_RE = re.compile(r"(?:^|[^0-9.])v?(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?")
_VERSION_RE = re.compile(r"(?:^|[^0-9])v(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?|^(\d+)$")
_PRERELEASE_TOKEN_RE = re.compile(r"(\d+|[A-Za-z]+)")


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


def _validate_release_url(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host not in _ALLOWED_RELEASE_HOSTS:
        raise ValueError(f"untrusted GitHub release URL host: {host or '<empty>'}")
    return str(url).strip()


def default_release_fetch(url: str, timeout: float) -> dict[str, Any]:
    import json
    from urllib.parse import urljoin

    current_url = _validate_release_url(url)
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
    }
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        for _ in range(_MAX_RELEASE_REDIRECTS + 1):
            with client.stream("GET", current_url, headers=headers) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("GitHub Releases API redirect missing Location header")
                    current_url = _validate_release_url(urljoin(current_url, location))
                    continue
                response.raise_for_status()
                chunks = bytearray()
                for chunk in response.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > MAX_RELEASE_RESPONSE_BYTES:
                        raise ValueError("GitHub Releases API response exceeded size limit")
                payload = json.loads(chunks.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("GitHub Releases API returned a non-object payload")
                return payload
    raise ValueError("GitHub Releases API exceeded maximum redirects")


class GitHubUpdateChecker:
    """Thread-safe, explicitly triggered background release checker."""

    def __init__(
        self,
        *,
        current_version: str = __version__,
        api_url: str = GITHUB_RELEASES_API,
        fetcher: Callable[[str, float], dict[str, Any]] | None = None,
        timeout_seconds: float = 5.0,
        cache_seconds: float = 300.0,
    ) -> None:
        self.current_version = current_version
        self.api_url = api_url
        self.fetcher = fetcher or default_release_fetch
        self.timeout_seconds = max(0.5, float(timeout_seconds))
        self.cache_seconds = max(0.0, float(cache_seconds))
        self._lock = threading.RLock()
        self._state: dict[str, Any] = {
            "status": "idle",
            "current_version": current_version,
            "latest_version": None,
            "tag_name": None,
            "html_url": None,
            "checked_at": None,
            "error": None,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def start(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            status = self._state.get("status")
            checked_at = float(self._state.get("checked_at") or 0.0)
            fresh = checked_at and time.time() - checked_at < self.cache_seconds
            if status == "checking" or (fresh and not force):
                return dict(self._state)
            self._state.update({
                "status": "checking",
                "error": None,
            })
        thread = threading.Thread(target=self._run, daemon=True, name="bdf-studio-update-check")
        thread.start()
        return self.status()

    def _finish(self, updates: dict[str, Any]) -> None:
        with self._lock:
            self._state.update(updates)
            self._state["checked_at"] = time.time()
            self._state["current_version"] = self.current_version

    def _run(self) -> None:
        try:
            payload = self.fetcher(self.api_url, self.timeout_seconds)
            tag_name = str(payload.get("tag_name") or payload.get("name") or "").strip()
            latest_version = parse_version(tag_name)
            if latest_version is None:
                raise ValueError("GitHub latest release did not contain a numeric tag")
            html_url = str(payload.get("html_url") or "").strip() or GITHUB_RELEASES_PAGE
            parsed_url = urlparse(html_url)
            if not (
                parsed_url.scheme == "https"
                and parsed_url.netloc.lower() == "github.com"
                and (
                    parsed_url.path == "/LiJiaHua1024/BDF-Studio/releases"
                    or parsed_url.path.startswith("/LiJiaHua1024/BDF-Studio/releases/")
                                    )
            ):
                html_url = GITHUB_RELEASES_PAGE
            latest_text = ".".join(str(part) for part in latest_version)
            newer = version_is_newer(tag_name, self.current_version)
            self._finish({
                "status": "update_available" if newer else "current",
                "latest_version": latest_text,
                "tag_name": tag_name,
                "html_url": html_url,
                "error": None,
            })
        except Exception as exc:
            self._finish({
                "status": "unavailable",
                "latest_version": None,
                "tag_name": None,
                "html_url": None,
                "error": str(exc)[:240],
            })
