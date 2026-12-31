"""Optional local HTTP client for ACE Music V1 Flash (acemusic service).

BDF Studio communicates only with a user-installed local `acemusic` HTTP daemon
(default loopback `http://127.0.0.1:23765..23784`). BDF Studio never bundles
ACE Music V1 Flash weights or relies on CC BY-NC SheetSage2 for score export.
"""
from __future__ import annotations

import ipaddress
import math
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
import numpy as np
import soundfile as sf

from bdf_studio.core.audio_editing import auto_analyze_long_clip_tempo
from bdf_studio.core.audio_file_imports import probe_audio_file
from bdf_studio.core.desktop_logging import redact_log_text
from bdf_studio.core.models import AudioClip, Project, RenderMode, Track, TrackType
from bdf_studio.core.platform_utils import (
    atomic_replace,
    env_get,
    is_windows,
    sanitize_filename_component,
)
from bdf_studio.engines.processes import JobCancelled
from bdf_studio.exporters.abc_score import project_to_abc

DEFAULT_FLASH_HOST = "127.0.0.1"
DEFAULT_FLASH_PORT_START = 23765
DEFAULT_FLASH_PORT_END = 23784
FLASH_ENV_URL = "BDF_STUDIO_ACEMUSIC_URL"
FLASH_ALLOW_REMOTE_ENV = "BDF_STUDIO_ALLOW_REMOTE_FLASH"
FLASH_RELEASES_URL = "https://github.com/ACE-Music/ACE-Music-V1-Flash/releases/latest"
FLASH_LICENSE_NOTICE = (
    "ACE Music v1 Flash code is Apache-2.0; model weights use the ACE Music v1 Flash Community License "
    "(free for personal, open-source, and commercial use under $500,000 annual revenue; no competing hosted API). "
    "BDF Studio connects only to your local acemusic service and never bundles weights."
)
MAX_COMBINED_PROMPT_CHARS = 4096
MAX_PCM_FRAMES_PER_REQUEST = 1_536_000


class FlashUnavailableError(RuntimeError):
    """Raised when the local ACE Music v1 Flash daemon is unreachable or warming/unready."""


class FlashRequestError(ValueError):
    """Raised when a Flash request violates upstream input bounds or is rejected with 4xx."""


def windows_flash_start_hint() -> str:
    """Return a PowerShell start command keeping runtime, temp, and vLLM/Inductor caches in short ASCII paths on Windows."""
    return (
        'Windows PowerShell short ASCII-path workaround (avoids vLLM MAX_PATH, DistStoreError on non-ASCII TEMP, and tvm-ffi DLL load errors): '
        'New-Item -ItemType Directory -Force "C:\\acemusic_cache\\tmp" | Out-Null; '
        '$env:TEMP="C:\\acemusic_cache\\tmp"; '
        '$env:TMP="C:\\acemusic_cache\\tmp"; '
        '$env:ACEMUSIC_RUNTIME_DIR="C:\\acemusic_cache\\runtime"; '
        '$env:VLLM_DISABLE_COMPILE_CACHE="1"; '
        '$env:VLLM_CACHE_ROOT="C:\\acemusic_cache\\vllm"; '
        '$env:TORCHINDUCTOR_CACHE_DIR="C:\\acemusic_cache\\inductor"; '
        'acemusic service start --staged'
    )


_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _validate_session_id(session_id: str) -> str:
    sid = str(session_id or "").strip()
    if not sid or ".." in sid or not _SAFE_SESSION_ID_RE.match(sid):
        raise FlashRequestError(f"invalid ACE Music Flash session id: {session_id!r}")
    return sid


def _is_loopback_url(raw_url: str | None) -> bool:
    if not raw_url:
        return True
    parsed = urlparse(str(raw_url).strip())
    host = (parsed.hostname or "").strip().lower().strip("[]")
    if not host or host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _http_client(base_url: str | None = None, **kwargs: Any) -> httpx.Client:
    kwargs.setdefault("follow_redirects", False)
    if _is_loopback_url(base_url):
        kwargs.setdefault("trust_env", False)
    return httpx.Client(**kwargs)


def _remote_flash_allowed() -> bool:
    return str(env_get(FLASH_ALLOW_REMOTE_ENV, "") or "").strip() == "1"


def _normalize_base_url(raw: str, *, allow_non_loopback: bool = False) -> str:
    parsed = urlparse(raw.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise FlashRequestError(f"invalid ACE Music Flash URL: {raw!r}")
    host = (parsed.hostname or "").lower()
    if not allow_non_loopback and host not in {"127.0.0.1", "localhost", "::1"}:
        raise FlashRequestError(
            f"ACE Music Flash client allows local loopback hosts by default; set {FLASH_ALLOW_REMOTE_ENV}=1 to allow a remote URL"
        )
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def _is_acemusic_identity(client: httpx.Client, base_url: str) -> dict[str, Any] | None:
    try:
        response = client.get(f"{base_url}/api/identity", timeout=0.35)
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    try:
        payload = response.json()
    except ValueError:
        return None
    if isinstance(payload, dict) and payload.get("service") == "acemusic":
        return payload
    return None


def _validate_positive_timeout(value: float, name: str = "timeout") -> float:
    timeout_val = float(value)
    if not math.isfinite(timeout_val) or timeout_val <= 0.0:
        raise FlashRequestError(f"{name} must be finite and positive")
    return timeout_val


class AceMusicFlashClient:
    """Thin stateful HTTP client for the local `acemusic` desktop/CLI service."""

    def __init__(self, base_url: str | None = None, *, timeout: float = 15.0):
        self._explicit_base_url = (
            _normalize_base_url(base_url, allow_non_loopback=_remote_flash_allowed()) if base_url else None
        )
        self._timeout = _validate_positive_timeout(timeout, "timeout")
        self._cached_base_url: str | None = self._explicit_base_url
        self._cached_at: float = 0.0

    def invalidate_cache(self) -> None:
        if not self._explicit_base_url:
            self._cached_base_url = None
            self._cached_at = 0.0

    def discover(self, force: bool = False) -> str | None:
        if self._explicit_base_url:
            with _http_client(self._explicit_base_url) as client:
                if _is_acemusic_identity(client, self._explicit_base_url) is not None:
                    return self._explicit_base_url
            return None

        env_url = (env_get(FLASH_ENV_URL, "") or "").strip()
        if env_url:
            normalized = _normalize_base_url(env_url, allow_non_loopback=_remote_flash_allowed())
            with _http_client(normalized) as client:
                if _is_acemusic_identity(client, normalized) is not None:
                    self._cached_base_url = normalized
                    self._cached_at = time.monotonic()
                    return normalized
            self._cached_base_url = None
            return None

        if not force and self._cached_at > 0.0 and (time.monotonic() - self._cached_at) < 2.0:
            if self._cached_base_url is None:
                return None
            with _http_client(self._cached_base_url) as client:
                if _is_acemusic_identity(client, self._cached_base_url) is not None:
                    return self._cached_base_url

        ports = list(range(DEFAULT_FLASH_PORT_START, DEFAULT_FLASH_PORT_END + 1))

        def _probe(port: int) -> str | None:
            candidate = f"http://{DEFAULT_FLASH_HOST}:{port}"
            with _http_client(candidate) as probe_client:
                if _is_acemusic_identity(probe_client, candidate) is not None:
                    return candidate
            return None

        with ThreadPoolExecutor(max_workers=min(8, max(1, len(ports)))) as executor:
            for hit in executor.map(_probe, ports):
                if hit is not None:
                    self._cached_base_url = hit
                    self._cached_at = time.monotonic()
                    return hit

        self._cached_base_url = None
        self._cached_at = time.monotonic()
        return None

    def _require_base_url(self) -> str:
        base_url = self.discover()
        if not base_url:
            msg = (
                "Local ACE Music v1 Flash service was not detected on 127.0.0.1:23765–23784. "
                f"Start `acemusic service start` (add `--staged` on 16 GB GPUs for Demucs headroom) or open the ACE Music app ({FLASH_RELEASES_URL})."
            )
            if is_windows():
                msg = f"{msg} {windows_flash_start_hint()}"
            raise FlashUnavailableError(msg)
        return base_url

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        req_timeout = self._timeout if timeout is None else _validate_positive_timeout(timeout, "timeout")
        base_url = self._require_base_url()
        url = f"{base_url}{path}"
        try:
            with _http_client(base_url, timeout=req_timeout) as client:
                response = client.request(method, url, json=json_body, params=params)
        except httpx.ConnectError as exc:
            self.invalidate_cache()
            raise FlashUnavailableError(f"ACE Music Flash connection failed: {exc}") from exc
        except httpx.HTTPError as exc:
            raise FlashUnavailableError(f"ACE Music Flash HTTP error: {exc}") from exc

        if response.status_code == 503:
            detail = self._extract_error_message(response) or "ACE Music Flash models are still loading or unready"
            raise FlashUnavailableError(detail)
        if 400 <= response.status_code < 500:
            detail = self._extract_error_message(response) or f"ACE Music Flash rejected request ({response.status_code})"
            raise FlashRequestError(detail)
        if response.status_code >= 500:
            detail = self._extract_error_message(response) or f"ACE Music Flash server error ({response.status_code})"
            raise FlashUnavailableError(detail)
        if not (200 <= response.status_code < 300):
            raise FlashUnavailableError(
                f"ACE Music Flash returned unexpected HTTP status {response.status_code} for {path}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise FlashUnavailableError(f"ACE Music Flash returned invalid JSON for {path}") from exc
        if not isinstance(payload, dict):
            raise FlashUnavailableError(f"ACE Music Flash returned unexpected payload for {path}")
        return payload

    @staticmethod
    def _extract_error_message(response: httpx.Response, *, fallback: str = "") -> str:
        try:
            data = response.json()
            if isinstance(data, dict):
                raw_msg = str(data.get("error") or data.get("detail") or data.get("message") or "").strip()
                if raw_msg:
                    return redact_log_text(raw_msg)[:200]
        except ValueError:
            pass
        text = " ".join((response.text or "").split()).strip()
        if not text:
            return fallback
        if "<" in text or "Traceback" in text or len(text) > 160:
            return fallback
        return redact_log_text(text)[:160]

    def status(self, force: bool = False) -> dict[str, Any]:
        base = {
            "available": False,
            "base_url": None,
            "version": None,
            "readiness": "offline",
            "busy": False,
            "current": None,
            "queued_count": 0,
            "lm_backend": None,
            "flash_precision": None,
            "audio_backend": None,
            "audio_device": None,
            "warmup_seconds": None,
            "error": "",
            "install_url": FLASH_RELEASES_URL,
            "license_notice": FLASH_LICENSE_NOTICE,
            "windows_start_hint": windows_flash_start_hint() if is_windows() else "",
        }
        base_url = self.discover(force=force)
        if not base_url:
            base["error"] = "local acemusic service not running on 127.0.0.1:23765–23784 (use `acemusic service start --staged` on 16 GB GPUs)"
            if is_windows():
                base["error"] = f"{base['error']} — {windows_flash_start_hint()}"
            return base

        base["base_url"] = base_url
        try:
            with _http_client(base_url, timeout=2.5) as client:
                identity_res = client.get(f"{base_url}/api/identity")
                identity = identity_res.json() if identity_res.status_code == 200 else {}
                info_res = client.get(f"{base_url}/api/info")
                if info_res.status_code != 200:
                    base["error"] = f"/api/info returned {info_res.status_code}"
                    return base
                info = info_res.json()
        except (httpx.HTTPError, ValueError) as exc:
            self.invalidate_cache()
            base["error"] = str(exc)
            return base

        queued = info.get("queued") if isinstance(info.get("queued"), list) else []
        base.update(
            {
                "available": True,
                "version": str(identity.get("version") or ""),
                "readiness": str(info.get("readiness") or "ready"),
                "busy": bool(info.get("busy")),
                "current": info.get("current"),
                "queued_count": len(queued),
                "lm_backend": info.get("lm_backend"),
                "flash_precision": info.get("flash_precision"),
                "audio_backend": info.get("audio_backend"),
                "audio_device": info.get("audio_device"),
                "warmup_seconds": info.get("warmup_seconds"),
            }
        )
        return base

    def wake(self, vram=None) -> dict[str, Any]:
        state = self.status(force=True)
        if not state["available"]:
            self._require_base_url()
            raise FlashUnavailableError(state.get("error") or "ACE Music Flash service is unavailable")
        if vram is not None:
            vram.evict_all()
        if state["readiness"] == "cold":
            self._request_json("POST", "/api/model/wake", json_body={})
            return self.status(force=True)
        return state

    def shutdown_service(self, *, timeout_s: float = 15.0) -> dict[str, Any]:
        """Gracefully unload or stop a resident local Flash server to reclaim GPU VRAM."""
        timeout_val = _validate_positive_timeout(timeout_s, "timeout_s")
        base_url = self.discover(force=False)
        if not base_url:
            return {
                "ok": True,
                "released": True,
                "was_running": False,
                "method": "already_offline",
                "message": "ACE Music Flash service is not running",
            }
        method = "none"
        last_error = ""
        for route in ("/api/model/sleep", "/api/model/unload", "/api/shutdown"):
            try:
                with _http_client(base_url, timeout=3.0) as client:
                    response = client.post(f"{base_url}{route}", json={})
                if 200 <= response.status_code < 300:
                    method = route
                    break
                if response.status_code != 404:
                    last_error = f"{route} returned {response.status_code}"
            except httpx.HTTPError as exc:
                # /api/shutdown can terminate the server socket cleanly before HTTP reply completes.
                if route == "/api/shutdown":
                    method = route
                    break
                last_error = str(exc)

        released = False
        deadline = time.monotonic() + max(0.2, timeout_val)
        if method in {"/api/model/sleep", "/api/model/unload", "/api/shutdown"}:
            while True:
                state = self.status(force=True)
                if not state.get("available") or state.get("readiness") == "cold":
                    released = True
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.25)
        self.invalidate_cache()
        if released:
            return {
                "ok": True,
                "released": True,
                "was_running": True,
                "method": method,
                "message": f"Released ACE Music Flash VRAM via {method}",
            }
        return {
            "ok": False,
            "released": False,
            "was_running": True,
            "method": method,
            "message": last_error or "ACE Music Flash server remained ready after unload/shutdown request",
        }

    def create_session(
        self,
        *,
        caption: str,
        lyrics: str = "",
        score: str | None = None,
        abc: bool = True,
        duration: float | None = None,
        seed: int | None = None,
        bpm: float | None = None,
        keyscale: str | None = None,
        timesignature: int | None = None,
        streaming: bool = True,
    ) -> dict[str, Any]:
        cleaned_caption = str(caption or "").strip()
        if not cleaned_caption:
            raise FlashRequestError("ACE Music Flash caption cannot be empty")
        normalized_lyrics = str(lyrics or "").strip()
        if len(cleaned_caption) + len(normalized_lyrics) > MAX_COMBINED_PROMPT_CHARS:
            raise FlashRequestError(
                f"caption + lyrics exceed ACE Music Flash's {MAX_COMBINED_PROMPT_CHARS}-character limit"
            )

        body: dict[str, Any] = {
            "caption": cleaned_caption,
            "streaming": bool(streaming),
        }
        if normalized_lyrics:
            body["lyrics"] = normalized_lyrics
        if score is not None and score.strip():
            stripped_score = score.strip()
            if "K:" not in stripped_score and "X:" not in stripped_score:
                raise FlashRequestError("ABC score must contain a valid X:/K: header")
            body["score"] = stripped_score
        else:
            body["abc"] = bool(abc)
        if duration is not None:
            if isinstance(duration, bool):
                raise FlashRequestError("duration must be a number between 0.08 and 600.0 seconds")
            dur_value = float(duration)
            if not math.isfinite(dur_value) or dur_value < 0.08 or dur_value > 600.0:
                raise FlashRequestError("duration must be between 0.08 and 600.0 seconds")
            body["duration"] = dur_value
        if seed is not None:
            if isinstance(seed, bool) or (isinstance(seed, float) and (not math.isfinite(seed) or not seed.is_integer())):
                raise FlashRequestError("seed must be an integer between -1 and 9223372036854775807")
            seed_val = int(seed)
            if seed_val < -1 or seed_val > (1 << 63) - 1:
                raise FlashRequestError("seed must be an integer between -1 and 9223372036854775807")
            body["seed"] = seed_val
        if bpm is not None:
            if isinstance(bpm, bool):
                raise FlashRequestError("bpm must be a number between 20.0 and 360.0")
            bpm_value = float(bpm)
            if not math.isfinite(bpm_value) or bpm_value < 20.0 or bpm_value > 360.0:
                raise FlashRequestError("bpm must be between 20.0 and 360.0")
            body["bpm"] = bpm_value
        if keyscale:
            cleaned_keyscale = str(keyscale).strip()
            if len(cleaned_keyscale) > 64 or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in cleaned_keyscale):
                raise FlashRequestError("keyscale must be at most 64 printable characters")
            body["keyscale"] = cleaned_keyscale
        if timesignature is not None:
            if isinstance(timesignature, bool) or (isinstance(timesignature, float) and (not math.isfinite(timesignature) or not timesignature.is_integer())):
                raise FlashRequestError("timesignature must be an integer between 1 and 16")
            ts_val = int(timesignature)
            if not 1 <= ts_val <= 16:
                raise FlashRequestError("timesignature must be an integer between 1 and 16")
            body["timesignature"] = ts_val

        return self._request_json("POST", "/api/sessions", json_body=body, timeout=30.0)

    def get_session(self, session_id: str) -> dict[str, Any]:
        sid = _validate_session_id(session_id)
        return self._request_json("GET", f"/api/sessions/{sid}")

    def poll_events(self, session_id: str, since: int = 0) -> dict[str, Any]:
        sid = _validate_session_id(session_id)
        return self._request_json(
            "GET",
            f"/api/sessions/{sid}/events",
            params={"since": max(0, int(since))},
        )

    def fetch_pcm(self, session_id: str, start: int, end: int, mix: str = "preview") -> bytes:
        sid = _validate_session_id(session_id)
        s = int(start)
        e = int(end)
        if s < 0 or e <= s:
            raise FlashRequestError("PCM range must satisfy 0 <= start < end")
        if e - s > MAX_PCM_FRAMES_PER_REQUEST:
            raise FlashRequestError(f"PCM request exceeds {MAX_PCM_FRAMES_PER_REQUEST}-frame cap")
        if mix not in {"preview", "track"}:
            raise FlashRequestError("PCM mix must be 'preview' or 'track'")
        base_url = self._require_base_url()
        try:
            with _http_client(base_url, timeout=30.0) as client:
                response = client.get(
                    f"{base_url}/api/sessions/{sid}/pcm",
                    params={"start": s, "end": e, "mix": mix},
                )
        except httpx.HTTPError as exc:
            raise FlashUnavailableError(f"ACE Music Flash PCM stream failed: {exc}") from exc
        if 400 <= response.status_code < 500:
            raise FlashRequestError(self._extract_error_message(response) or f"invalid PCM range ({response.status_code})")
        if response.status_code >= 500:
            raise FlashUnavailableError(self._extract_error_message(response) or f"PCM server error ({response.status_code})")
        if not (200 <= response.status_code < 300):
            raise FlashUnavailableError(f"ACE Music Flash PCM stream returned unexpected status ({response.status_code})")
        return bytes(response.content)

    def download_audio(self, session_id: str, output_path: Path, fmt: Literal["wav", "flac", "mp3"] = "wav") -> Path:
        sid = _validate_session_id(session_id)
        if fmt not in {"wav", "flac", "mp3"}:
            raise FlashRequestError(f"unsupported Flash audio format: {fmt}")
        base_url = self._require_base_url()
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with _http_client(base_url, timeout=120.0) as client:
                with client.stream("GET", f"{base_url}/api/sessions/{sid}/{fmt}") as response:
                    if 400 <= response.status_code < 500:
                        response.read()
                        detail = self._extract_error_message(
                            response,
                            fallback=f"audio download rejected ({response.status_code})",
                        )
                        raise FlashRequestError(detail)
                    if response.status_code >= 500:
                        response.read()
                        detail = self._extract_error_message(
                            response,
                            fallback=f"audio download failed ({response.status_code})",
                        )
                        raise FlashUnavailableError(detail)
                    if not (200 <= response.status_code < 300):
                        raise FlashUnavailableError(f"audio download returned unexpected status ({response.status_code})")
                    with temp.open("wb") as handle:
                        for chunk in response.iter_bytes():
                            handle.write(chunk)
            atomic_replace(temp, target)
            return target
        except httpx.HTTPError as exc:
            raise FlashUnavailableError(f"ACE Music Flash download failed: {exc}") from exc
        finally:
            temp.unlink(missing_ok=True)

    def control_session(self, session_id: str, action: Literal["pause", "resume", "stop"]) -> dict[str, Any]:
        sid = _validate_session_id(session_id)
        if action not in {"pause", "resume", "stop"}:
            raise FlashRequestError(f"unsupported session action: {action}")
        return self._request_json("POST", f"/api/sessions/{sid}/{action}", json_body={})

    def retake_session(
        self,
        session_id: str,
        *,
        seconds: float | None = None,
        abc_prefix: str | None = None,
        seed: int | None = None,
    ) -> dict[str, Any]:
        sid = _validate_session_id(session_id)
        body: dict[str, Any] = {}
        if seconds is not None:
            if isinstance(seconds, bool):
                raise FlashRequestError("retake seconds must be within [0, 600]")
            sec = float(seconds)
            if not math.isfinite(sec) or sec < 0.0 or sec > 600.0:
                raise FlashRequestError("retake seconds must be within [0, 600]")
            body["seconds"] = sec
        elif abc_prefix is not None and abc_prefix.strip():
            prefix_text = abc_prefix.strip()
            if "\x00" in prefix_text or len(prefix_text) > 32768:
                raise FlashRequestError("abc_prefix must be at most 32768 characters without null bytes")
            body["abc_prefix"] = prefix_text
        else:
            raise FlashRequestError("retake requires either `seconds` or a non-empty `abc_prefix`")
        if seed is not None:
            if isinstance(seed, bool) or (isinstance(seed, float) and (not math.isfinite(seed) or not seed.is_integer())):
                raise FlashRequestError("seed must be an integer between -1 and 9223372036854775807")
            seed_val = int(seed)
            if seed_val < -1 or seed_val > (1 << 63) - 1:
                raise FlashRequestError("seed must be an integer between -1 and 9223372036854775807")
            body["seed"] = seed_val
        return self._request_json("POST", f"/api/sessions/{sid}/retake", json_body=body, timeout=30.0)

    def wait_and_download(
        self,
        session_id: str,
        output_path: Path,
        *,
        fmt: Literal["wav", "flac", "mp3"] = "wav",
        timeout_s: float = 600.0,
        poll_interval_s: float = 0.5,
        cancellation=None,
        progress=None,
    ) -> dict[str, Any]:
        sid = _validate_session_id(session_id)
        timeout_val = float(timeout_s)
        poll_val = float(poll_interval_s)
        if not math.isfinite(timeout_val) or timeout_val <= 0.0:
            raise FlashRequestError("timeout_s must be a finite positive number")
        if not math.isfinite(poll_val) or poll_val < 0.0:
            raise FlashRequestError("poll_interval_s must be a finite non-negative number")
        deadline = time.monotonic() + timeout_val
        seen_seq = 0
        metadata: dict[str, Any] = {}
        abc_final: str = ""
        abc_latest: str = ""
        abc_event_is_final = False
        last_audio_end = 0
        final_status = "running"
        finished_cleanly = False

        try:
            while time.monotonic() < deadline:
                if cancellation is not None and cancellation.cancelled:
                    try:
                        self.control_session(sid, "stop")
                    except Exception:
                        pass
                    finished_cleanly = True
                    raise JobCancelled("Flash generation cancelled")

                page = self.poll_events(sid, since=seen_seq)
                events = page.get("events") if isinstance(page.get("events"), list) else []
                for event in events:
                    if not isinstance(event, dict):
                        continue
                    seen_seq = max(seen_seq, int(event.get("seq") or seen_seq))
                    kind = event.get("event")
                    if kind == "metadata" and isinstance(event.get("metadata"), dict):
                        metadata = dict(event["metadata"])
                    elif kind == "abc_final":
                        abc_final = str(event.get("text") or abc_final)
                    elif kind == "abc":
                        # Generated scores can stream partial `abc` events. An `abc` event
                        # is final only when the matching stage boundary says the score was
                        # supplied/retained/transcribed rather than still being generated.
                        abc_latest = str(event.get("text") or abc_latest)
                    elif (
                        kind == "stage_end"
                        and event.get("stage") == "abc"
                        and event.get("reason") in {"given", "retained", "transcribed"}
                    ):
                        abc_event_is_final = True
                    elif kind == "audio":
                        last_audio_end = max(last_audio_end, int(event.get("end") or 0))
                        if progress is not None:
                            dur_s = float(metadata.get("duration") or 0.0)
                            rendered_s = last_audio_end / 48000.0
                            ratio = min(0.92, rendered_s / dur_s) if dur_s > 0 else 0.5
                            progress(ratio, f"Flash streaming: {rendered_s:.1f}s")
                    elif kind == "error":
                        raise FlashUnavailableError(str(event.get("message") or "ACE Music Flash generation failed"))

                final_status = str(page.get("status") or "")
                if final_status == "complete":
                    finished_cleanly = True
                    saved = self.download_audio(sid, output_path, fmt=fmt)
                    return {
                        "status": final_status,
                        "output_path": str(saved),
                        "metadata": metadata,
                        "abc_final": abc_final or (abc_latest if abc_event_is_final else ""),
                        "samples": last_audio_end,
                    }
                if final_status == "stopped":
                    finished_cleanly = True
                    raise JobCancelled("ACE Music Flash session was stopped before completion")
                if final_status == "failed":
                    finished_cleanly = True
                    raise FlashUnavailableError("ACE Music Flash session failed")
                time.sleep(poll_val)

            raise FlashUnavailableError(f"ACE Music Flash timed out after {timeout_val:.0f}s waiting for {sid}")
        finally:
            if not finished_cleanly:
                try:
                    self.control_session(sid, "stop")
                except Exception:
                    pass


def start_flash_project_session(
    client: AceMusicFlashClient,
    project: Project,
    *,
    caption: str,
    mode: Literal["score", "prompt"] = "score",
    track_id: str | None = None,
    include_chords: bool = True,
    include_ins: bool = False,
    lyrics: str | None = None,
    score: str | None = None,
    duration: float | None = None,
    seed: int | None = None,
    bpm: float | None = None,
    keyscale: str | None = None,
    timesignature: int | None = None,
    streaming: bool = True,
    use_abc: bool = True,
    vram=None,
) -> dict[str, Any]:
    """Export project ABC/lyrics if requested and start a local Flash session."""
    abc_meta: dict[str, Any] | None = None
    score_text = score.strip() if isinstance(score, str) and score.strip() else None
    effective_lyrics = lyrics
    effective_bpm = bpm
    effective_keyscale = keyscale
    effective_timesignature = timesignature
    effective_duration = duration

    if mode == "score" and score_text is None:
        abc_meta = project_to_abc(
            project,
            track_id=track_id,
            include_chords=include_chords,
            include_ins=include_ins,
        )
        score_text = str(abc_meta["abc"])
        if effective_lyrics is None:
            effective_lyrics = str(abc_meta.get("lyrics") or "")
        if effective_bpm is None:
            effective_bpm = float(abc_meta["bpm"])
        if effective_keyscale is None:
            effective_keyscale = str(abc_meta["keyscale"])
        if effective_timesignature is None:
            effective_timesignature = int(abc_meta["timesignature"])
        if effective_duration is None:
            effective_duration = min(600.0, max(1.0, float(abc_meta["duration_seconds"])))

    client.wake(vram=vram)
    session = client.create_session(
        caption=caption,
        lyrics=str(effective_lyrics or ""),
        score=score_text,
        abc=True if score_text is not None else bool(use_abc),
        duration=effective_duration,
        seed=seed,
        bpm=effective_bpm,
        keyscale=effective_keyscale,
        timesignature=effective_timesignature,
        streaming=streaming,
    )
    return {
        "session": session,
        "abc": score_text or "",
        "lyrics": str(effective_lyrics or ""),
        "meta": abc_meta,
    }


def generate_audio_file(
    client: AceMusicFlashClient,
    output_path: Path,
    *,
    caption: str,
    lyrics: str = "",
    score: str | None = None,
    duration: float | None = None,
    bpm: float | None = None,
    keyscale: str | None = None,
    timesignature: int | None = None,
    seed: int | None = None,
    vram=None,
    cancellation=None,
    progress=None,
) -> dict[str, Any]:
    """Synchronously wake local Flash, run a generation session, and download WAV output."""
    client.wake(vram=vram)
    if progress is not None:
        progress(0.12, "starting ACE Music v1 Flash session")
    session = client.create_session(
        caption=caption,
        lyrics=lyrics,
        score=score,
        abc=True if score is not None else False,
        duration=duration,
        seed=seed,
        bpm=bpm,
        keyscale=keyscale,
        timesignature=timesignature,
        streaming=True,
    )
    raw_sid = str(session.get("session_id") or session.get("id") or "")
    if not raw_sid:
        raise FlashUnavailableError("ACE Music Flash did not return a session id")
    session_id = _validate_session_id(raw_sid)
    completed = client.wait_and_download(
        session_id,
        output_path,
        fmt="wav",
        cancellation=cancellation,
        progress=progress,
    )
    return {"session": session, "session_id": session_id, **completed}


def fit_wav_to_duration(wav_path: Path, target_seconds: float) -> Path:
    """Trim or zero-pad a generated WAV to exact target duration for sample-aligned A/B compare."""
    target_s = float(target_seconds)
    if not math.isfinite(target_s) or target_s <= 0.0:
        raise FlashRequestError("target_seconds must be a finite positive number")
    data, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
    target_frames = max(1, int(round(target_s * int(sr))))
    if len(data) > target_frames:
        data = data[:target_frames].copy()
        fade = min(len(data), max(1, int(round(0.01 * sr))))
        data[-fade:, :] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)[:, None]
    elif len(data) < target_frames:
        pad = np.zeros((target_frames - len(data), data.shape[1]), dtype=np.float32)
        data = np.concatenate([data, pad], axis=0)
    tmp_path = wav_path.with_name(f".{wav_path.stem}.{uuid.uuid4().hex}.tmp{wav_path.suffix or '.wav'}")
    try:
        sf.write(str(tmp_path), data, int(sr), subtype="PCM_24")
        atomic_replace(tmp_path, wav_path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return wav_path


def import_flash_session_to_project(
    client: AceMusicFlashClient,
    store,
    render_service,
    project_id: str,
    session_id: str,
    uploads_dir: Path,
    *,
    track_name: str = "",
    start_ticks: int = 0,
    split_stems: bool = False,
    extract_vocal_midi: bool = False,
) -> dict[str, Any]:
    """Download a completed Flash session WAV into UPLOADS and place it on a track."""
    sid = _validate_session_id(session_id)
    project = store.get(project_id)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    safe_sid = sanitize_filename_component(sid[:16], fallback="session", preserve_spaces=False)
    dest = uploads_dir / f"{uuid.uuid4().hex[:10]}_flash_{safe_sid}.wav"
    client.download_audio(sid, dest, fmt="wav")
    project_saved = False
    try:
        info = probe_audio_file(dest, decode_exact=False)
        duration_seconds = float(info["duration_seconds"])
        if duration_seconds <= 0.0:
            raise FlashRequestError("downloaded Flash audio has non-positive duration")
        safe_start = max(0, int(start_ticks))
        resolved_name = str(track_name or "").strip() or f"Flash — {project.title[:28]}"
        track = project.add_track(Track(name=resolved_name, type=TrackType.ACCOMPANIMENT, color="#46b6ff"))
        duration_ticks = max(1, project.seconds_to_ticks_from(safe_start, duration_seconds))
        clip = AudioClip(path=str(dest), start_ticks=safe_start, duration_ticks=duration_ticks, label=resolved_name)
        auto_analyze_long_clip_tempo(project, clip)
        track.clips.append(clip)
        track.clips.sort(key=lambda item: item.start_ticks)
        store.save(project)
        project_saved = True
        sep_job = None
        should_split = bool(split_stems) or bool(extract_vocal_midi)
        if should_split:
            sep_job = render_service.create_job(
                project.id,
                RenderMode.SEPARATE,
                track.id,
                source_audio=str(dest),
                clip_id=clip.id,
                auto_extract_vocal_midi=bool(extract_vocal_midi),
            )
    except Exception:
        if not project_saved:
            dest.unlink(missing_ok=True)
        raise

    return {
        "project": project,
        "track": track,
        "clip": clip,
        "audio_path": dest,
        "separation_job": sep_job,
    }
