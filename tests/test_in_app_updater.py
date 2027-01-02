"""End-to-end tests for in-app release checking, mirror racing, resumable multi-part downloads, and install prep."""
from __future__ import annotations

import hashlib
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from bdf_studio.core.update_check import (
    GitHubUpdateChecker,
    build_candidate_download_urls,
    race_download_sources,
)
from bdf_studio.server import app as server_app


def _make_fake_installer(size: int = 512 * 1024) -> tuple[bytes, str]:
    header = b"MZ" + b"\x90\x00" + b"BDFSTUDIO-INSTALLER-TEST"
    pattern = bytes(range(256))
    repeat = (size - len(header)) // len(pattern) + 1
    payload = (header + pattern * repeat)[:size]
    return payload, hashlib.sha256(payload).hexdigest().lower()


class _RangeServer:
    def __init__(self, payload: bytes, *, serve_html: bool = False, support_range: bool = True) -> None:
        self.payload = payload
        self.serve_html = serve_html
        self.support_range = support_range
        self.range_requests = 0

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args):
                return

            def do_GET(self):
                if parent.serve_html:
                    body = b"<html><body>proxy error</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                range_header = self.headers.get("Range")
                if parent.support_range and range_header:
                    m = re.match(r"bytes=(\d+)-(\d*)", range_header.strip())
                    if m:
                        parent.range_requests += 1
                        start = int(m.group(1))
                        end = int(m.group(2)) if m.group(2) else len(parent.payload) - 1
                        end = min(end, len(parent.payload) - 1)
                        chunk = parent.payload[start : end + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(parent.payload)}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return

                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(parent.payload)))
                self.end_headers()
                self.wfile.write(parent.payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/BDFStudio-Setup-x64.exe"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _RangeServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._server.shutdown()
        self._server.server_close()


def _wait_for(predicate, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_latest_json_parsing_preferences_and_cache_cleanup(tmp_path: Path):
    cache_dir = tmp_path / "updates" / "cache"
    cache_dir.mkdir(parents=True)
    stale_old = cache_dir / "BDFStudio-0.1.0-Setup-x64.exe"
    stale_current = cache_dir / "BDFStudio-0.1.1-Setup-x64.exe"
    newer_keep = cache_dir / "BDFStudio-0.2.0-Setup-x64.exe"
    for p in (stale_old, stale_current, newer_keep):
        p.write_bytes(b"MZtest")

    payload_bytes, sha = _make_fake_installer(64 * 1024)
    newer_keep.write_bytes(payload_bytes)

    def fake_fetch(_url, _timeout):
        return {
            "version": "0.2.0",
            "tag_name": "v0.2.0",
            "published_at": "2027-01-03T00:00:00Z",
            "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
            "notes": "## Changes\n- Fixed bug",
            "assets": {
                "windows_nsis": {
                    "name": "BDFStudio-Setup-x64.exe",
                    "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                    "size": len(payload_bytes),
                    "sha256": sha,
                }
            },
        }

    checker = GitHubUpdateChecker(
        current_version="0.1.1",
        fetcher=fake_fetch,
        data_dir=tmp_path,
        can_auto_install=True,
    )
    assert not stale_old.exists()
    assert not stale_current.exists()
    assert newer_keep.exists()

    checker.start(force=True)
    assert _wait_for(lambda: checker.status()["status"] == "update_available")
    st = checker.status()
    assert st["latest_version"] == "0.2.0"
    assert st["release_notes"] == "## Changes\n- Fixed bug"
    assert st["asset_sha256"] == sha
    assert st["download"]["status"] == "ready"
    assert st["download"]["has_cached_installer"] is True

    # Ignore version & reopen project persistence.
    checker.update_preferences(auto_check=False, ignored_version="v0.2.0", pending_reopen_project_id="proj-abc")
    st2 = checker.status()
    assert st2["auto_check"] is False
    assert st2["ignored_version"] == "0.2.0"
    assert st2["is_ignored"] is True
    assert checker.consume_pending_reopen_project() == "proj-abc"
    assert checker.consume_pending_reopen_project() is None

    # Auto check respects auto_check=False.
    checker2 = GitHubUpdateChecker(current_version="0.1.1", fetcher=fake_fetch, data_dir=tmp_path, can_auto_install=True)
    assert checker2.status()["auto_check"] is False
    assert checker2.start(auto=True)["status"] == "idle"


def test_mirror_racing_rejects_html_proxy_and_downloads_verified_installer(tmp_path: Path):
    payload, sha = _make_fake_installer(256 * 1024)
    events: list[tuple[str, dict]] = []

    class BusStub:
        def publish(self, name: str, data: dict):
            events.append((name, data))

    with _RangeServer(payload, serve_html=True) as bad_proxy, _RangeServer(payload, support_range=True) as good_srv:
        # Verify mirror prober rejects HTML error page even on HTTP 200 and picks valid PE stream.
        candidates = [
            {"url": bad_proxy.url, "label": "bad-html-proxy", "kind": "mirror"},
            {"url": good_srv.url, "label": "good-local", "kind": "official"},
        ]
        ranked = race_download_sources(candidates, timeout=2.0, require_mz=True)
        assert len(ranked) == 1
        assert ranked[0]["label"] == "good-local"
        assert ranked[0]["supports_range"] is True

        def fake_fetch(_url, _timeout):
            return {
                "version": "0.2.0",
                "tag_name": "v0.2.0",
                "published_at": "2027-01-03T00:00:00Z",
                "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
                "notes": "- Faster engine",
                "assets": {
                    "windows_nsis": {
                        "name": "BDFStudio-Setup-x64.exe",
                        "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                        "size": len(payload),
                        "sha256": sha,
                    }
                },
            }

        def fake_probe(_cand):
            return {
                "url": good_srv.url,
                "origin_url": good_srv.url,
                "label": "good-local",
                "kind": "official",
                "supports_range": True,
                "total_size": len(payload),
                "speed_bps": 10_000_000.0,
                "latency_s": 0.01,
            }

        checker = GitHubUpdateChecker(
            current_version="0.1.1",
            fetcher=fake_fetch,
            data_dir=tmp_path,
            event_bus=BusStub(),
            can_auto_install=True,
            mirror_fetcher=lambda _t: [],
            source_prober=fake_probe,
        )
        checker.start(force=True)
        assert _wait_for(lambda: checker.status()["status"] == "update_available")

        checker.start_download()
        assert _wait_for(lambda: checker.status()["download"]["status"] == "ready")
        dl = checker.status()["download"]
        assert dl["downloaded_bytes"] == len(payload)
        assert dl["total_bytes"] == len(payload)
        assert dl["has_cached_installer"] is True
        assert any(name == "system_update" for name, _ in events)

        prepared = checker.prepare_install(reopen_project_id="proj-42")
        assert prepared["ok"] is True
        assert prepared["args"] == [
            "/SILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CLOSEAPPLICATIONS",
            "/FORCECLOSEAPPLICATIONS",
            "/BDF_AUTOSTART",
        ]
        assert Path(prepared["installer_path"]).is_file()
        assert checker.consume_pending_reopen_project() == "proj-42"


def test_checksum_mismatch_deletes_corrupted_file(tmp_path: Path):
    payload, _real_sha = _make_fake_installer(128 * 1024)
    wrong_sha = "0" * 64

    with _RangeServer(payload, support_range=True) as srv:
        def fake_fetch(_url, _timeout):
            return {
                "version": "0.2.0",
                "tag_name": "v0.2.0",
                "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
                "assets": {
                    "windows_nsis": {
                        "name": "BDFStudio-Setup-x64.exe",
                        "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                        "size": len(payload),
                        "sha256": wrong_sha,
                    }
                },
            }

        def fake_probe(_cand):
            return {
                "url": srv.url,
                "origin_url": srv.url,
                "label": "local",
                "kind": "official",
                "supports_range": True,
                "total_size": len(payload),
                "speed_bps": 5_000_000.0,
                "latency_s": 0.01,
            }

        checker = GitHubUpdateChecker(
            current_version="0.1.1",
            fetcher=fake_fetch,
            data_dir=tmp_path,
            can_auto_install=True,
            mirror_fetcher=lambda _t: [],
            source_prober=fake_probe,
        )
        checker.start(force=True)
        assert _wait_for(lambda: checker.status()["status"] == "update_available")
        checker.start_download()
        assert _wait_for(lambda: checker.status()["download"]["status"] == "error")
        assert checker.status()["download"]["error_code"] == "checksum_mismatch"
        assert list((tmp_path / "updates" / "cache").glob("*.part")) == []
        assert list((tmp_path / "updates" / "cache").glob("*.exe")) == []


def test_insufficient_disk_space_blocks_download_before_writing(tmp_path: Path, monkeypatch):
    payload, sha = _make_fake_installer(128 * 1024)

    def fake_fetch(_url, _timeout):
        return {
            "version": "0.2.0",
            "tag_name": "v0.2.0",
            "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
            "assets": {
                "windows_nsis": {
                    "name": "BDFStudio-Setup-x64.exe",
                    "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                    "size": len(payload),
                    "sha256": sha,
                }
            },
        }

    def fake_probe(_cand):
        return {
            "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
            "origin_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
            "label": "GitHub",
            "kind": "official",
            "supports_range": True,
            "total_size": len(payload),
            "speed_bps": 5_000_000.0,
            "latency_s": 0.01,
        }

    import shutil
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(1024, 900, 124))

    checker = GitHubUpdateChecker(
        current_version="0.1.1",
        fetcher=fake_fetch,
        data_dir=tmp_path,
        can_auto_install=True,
        mirror_fetcher=lambda _t: [],
        source_prober=fake_probe,
    )
    checker.start(force=True)
    assert _wait_for(lambda: checker.status()["status"] == "update_available")
    checker.start_download()
    assert _wait_for(lambda: checker.status()["download"]["status"] == "error")
    dl = checker.status()["download"]
    assert dl["error_code"] == "insufficient_disk_space"
    assert dl["available_bytes"] == 124
    assert dl["required_bytes"] > 124


def test_build_candidate_download_urls_orders_and_filters_https():
    official = "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe"
    urls = build_candidate_download_urls(
        official,
        mirror_templates=["https://ghfast.top/{url}", "http://insecure.example/{url}"],
        prefer_mirrors=True,
    )
    assert [u["label"] for u in urls] == ["ghfast.top", "GitHub"]


def test_update_endpoints_preferences_and_remote_mode_guard(monkeypatch, tmp_path: Path):
    checker = GitHubUpdateChecker(current_version="0.1.1", data_dir=tmp_path, can_auto_install=True)
    monkeypatch.setattr(server_app, "update_checker", checker)
    client = TestClient(server_app.app)

    resp = client.put("/api/system/update/preferences", json={"auto_check": False, "ignored_version": "0.2.0"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["auto_check"] is False
    assert body["ignored_version"] == "0.2.0"

    monkeypatch.setattr(server_app, "_REMOTE_MODE_OVERRIDE", True)
    try:
        dl_resp = client.post("/api/system/update/download", json={"use_china_mirror": False})
        assert dl_resp.status_code == 403
        prep_resp = client.post("/api/system/update/prepare-install", json={})
        assert prep_resp.status_code == 403
    finally:
        monkeypatch.setattr(server_app, "_REMOTE_MODE_OVERRIDE", None)


def test_latest_json_supports_both_windows_inno_and_legacy_nsis(monkeypatch, tmp_path: Path):
    import os

    from bdf_studio.core.update_check import _detect_can_auto_install, _extract_release_record

    payload, sha = _make_fake_installer(32 * 1024)
    inno_record = _extract_release_record(
        {
            "version": "0.2.1",
            "tag_name": "v0.2.1",
            "assets": {
                "windows_inno": {
                    "name": "BDFStudio-Setup-x64.exe",
                    "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.1/BDFStudio-Setup-x64.exe",
                    "size": len(payload),
                    "sha256": sha,
                }
            },
        }
    )
    assert inno_record["asset_name"] == "BDFStudio-Setup-x64.exe"
    assert inno_record["asset_sha256"] == sha

    if os.name == "nt":
        for mode in ("windows_inno", "windows_nsis"):
            monkeypatch.setenv("BDF_STUDIO_INSTALL_MODE", mode)
            assert _detect_can_auto_install() is True
        monkeypatch.setenv("BDF_STUDIO_INSTALL_MODE", "portable")
        assert _detect_can_auto_install() is False


def test_race_download_sources_keeps_fast_sources_when_one_mirror_times_out():
    from bdf_studio.core.update_check import race_download_sources

    release_slow = threading.Event()
    candidates = [
        {"url": "https://fast.example/setup.exe", "label": "fast", "kind": "mirror"},
        {"url": "https://stalled.example/setup.exe", "label": "stalled", "kind": "mirror"},
    ]

    def fake_probe(candidate: dict[str, str]):
        if candidate["label"] == "fast":
            return {
                "url": candidate["url"],
                "origin_url": candidate["url"],
                "label": "fast",
                "kind": "mirror",
                "supports_range": True,
                "total_size": 1024,
                "speed_bps": 5_000_000.0,
                "latency_s": 0.02,
            }
        release_slow.wait(timeout=5.0)
        return None

    started = time.monotonic()
    try:
        ranked = race_download_sources(candidates, timeout=0.1, probe_fn=fake_probe)
    finally:
        release_slow.set()
    elapsed = time.monotonic() - started

    assert [item["label"] for item in ranked] == ["fast"]
    assert elapsed < 3.0


def test_event_bus_system_update_envelope_wraps_status_under_payload(tmp_path: Path):
    import asyncio

    from bdf_studio.server.events import EventBus

    async def _exercise():
        bus = EventBus()
        queue = bus.subscribe()
        checker = GitHubUpdateChecker(current_version="0.1.3", data_dir=tmp_path, event_bus=bus)
        checker._publish_update_event()
        event = await asyncio.wait_for(queue.get(), timeout=2.0)
        bus.unsubscribe(queue)
        return event

    event = asyncio.run(_exercise())
    assert event["type"] == "system_update"
    assert isinstance(event["payload"], dict)
    assert event["payload"]["current_version"] == "0.1.3"
    assert event["payload"]["status"] == "idle"


def test_github_api_304_etag_cache_preserves_sha256sums(monkeypatch):
    import json

    from bdf_studio.core import update_check as uc

    sha = "a" * 64
    calls: list[tuple[str, dict[str, str] | None]] = []

    def fake_fetch(url: str, timeout: float, *, max_bytes: int, headers=None, validate_fn=uc._validate_release_url):
        calls.append((url, headers))
        if url.endswith("/latest.json"):
            raise RuntimeError("latest.json unreachable")
        if url.endswith("/SHA256SUMS.txt"):
            return (200, {}, f"{sha}  BDFStudio-Setup-x64.exe\n".encode())
        if headers and headers.get("If-None-Match") == '"etag-1"':
            return (304, {}, b"")
        body = {
            "tag_name": "v0.2.1",
            "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.1",
            "body": "notes",
            "assets": [
                {
                    "name": "BDFStudio-Setup-x64.exe",
                    "browser_download_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.1/BDFStudio-Setup-x64.exe",
                    "size": 1024,
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.1/SHA256SUMS.txt",
                    "size": 128,
                },
            ],
        }
        return (200, {"etag": '"etag-1"'}, json.dumps(body).encode())

    monkeypatch.setattr(uc, "_fetch_bounded_bytes", fake_fetch)
    etag_cache: dict[str, tuple[str, dict]] = {}

    first = uc._fetch_latest_metadata_multi(
        api_url=uc.GITHUB_RELEASES_API,
        timeout=3.0,
        use_china_mirror=False,
        etag_cache=etag_cache,
    )
    second = uc._fetch_latest_metadata_multi(
        api_url=uc.GITHUB_RELEASES_API,
        timeout=3.0,
        use_china_mirror=False,
        etag_cache=etag_cache,
    )
    assert uc._extract_release_record(first)["asset_sha256"] == sha
    assert uc._extract_release_record(second)["asset_sha256"] == sha


def test_offline_check_preserves_ready_installer_and_prepare_requires_sha256(tmp_path: Path):
    payload, sha = _make_fake_installer(16 * 1024)
    cache_dir = tmp_path / "updates" / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached_exe = cache_dir / "BDFStudio-0.2.0-Setup-x64.exe"
    cached_exe.write_bytes(payload)

    fail_next = [False]

    def fetcher(_url: str, _timeout: float) -> dict:
        if fail_next[0]:
            raise RuntimeError("offline")
        return {
            "version": "0.2.0",
            "tag_name": "v0.2.0",
            "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
            "notes": "v0.2.0",
            "assets": {
                "windows_inno": {
                    "name": "BDFStudio-Setup-x64.exe",
                    "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                    "size": len(payload),
                    "sha256": sha,
                }
            },
        }

    checker = GitHubUpdateChecker(
        current_version="0.1.3",
        fetcher=fetcher,
        data_dir=tmp_path,
        can_auto_install=True,
    )
    checker.start(force=True)
    _wait_for(lambda: checker.status()["download"]["status"] == "ready")

    fail_next[0] = True
    checker.start(force=True)
    _wait_for(lambda: checker.status()["status"] == "update_available" and checker.status()["error"] == "offline")
    snap = checker.status()
    assert snap["latest_version"] == "0.2.0"
    assert snap["download"]["status"] == "ready"
    prepared = checker.prepare_install(reopen_project_id="proj-1")
    assert prepared["ok"] is True

    # Clearing reopen_project_id with None removes previously persisted ID.
    checker.prepare_install(reopen_project_id=None)
    assert checker.consume_pending_reopen_project() is None

    # Missing SHA-256 must never promote an unverified file or bypass prepare_install.
    checker_no_sha = GitHubUpdateChecker(
        current_version="0.1.3",
        fetcher=lambda _u, _t: {
            "version": "0.2.0",
            "tag_name": "v0.2.0",
            "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
            "assets": {"windows_inno": {"name": "BDFStudio-Setup-x64.exe", "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe", "size": len(payload)}},
        },
        data_dir=tmp_path,
        can_auto_install=True,
    )
    checker_no_sha.start(force=True)
    _wait_for(lambda: checker_no_sha.status()["status"] == "update_available")
    assert checker_no_sha.status()["download"]["status"] == "idle"


def test_newer_release_resets_older_ready_download_instead_of_deleting_it(tmp_path: Path):
    payload_a, sha_a = _make_fake_installer(16 * 1024)
    payload_b, sha_b = _make_fake_installer(20 * 1024)
    cache_dir = tmp_path / "updates" / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    exe_a = cache_dir / "BDFStudio-0.2.0-Setup-x64.exe"
    exe_a.write_bytes(payload_a)

    current_release = [
        {
            "version": "0.2.0",
            "tag_name": "v0.2.0",
            "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
            "assets": {"windows_inno": {"name": "BDFStudio-Setup-x64.exe", "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe", "size": len(payload_a), "sha256": sha_a}},
        }
    ]
    checker = GitHubUpdateChecker(
        current_version="0.1.3",
        fetcher=lambda _u, _t: current_release[0],
        data_dir=tmp_path,
        can_auto_install=True,
    )
    checker.start(force=True)
    _wait_for(lambda: checker.status()["download"]["status"] == "ready")

    current_release[0] = {
        "version": "0.2.1",
        "tag_name": "v0.2.1",
        "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.1",
        "assets": {"windows_inno": {"name": "BDFStudio-Setup-x64.exe", "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.1/BDFStudio-Setup-x64.exe", "size": len(payload_b), "sha256": sha_b}},
    }
    checker.start(force=True)
    _wait_for(lambda: checker.status()["latest_version"] == "0.2.1")
    assert checker.status()["download"]["status"] == "idle"
    assert exe_a.is_file()


def test_cancel_during_probing_returns_idle_not_network_error(tmp_path: Path):
    payload, sha = _make_fake_installer(16 * 1024)
    probing_started = threading.Event()
    release_probe = threading.Event()

    def slow_fail_probe(_cand: dict[str, str]):
        probing_started.set()
        release_probe.wait(timeout=3.0)
        return None

    checker = GitHubUpdateChecker(
        current_version="0.1.3",
        fetcher=lambda _u, _t: {
            "version": "0.2.0",
            "tag_name": "v0.2.0",
            "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
            "assets": {"windows_inno": {"name": "BDFStudio-Setup-x64.exe", "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe", "size": len(payload), "sha256": sha}},
        },
        data_dir=tmp_path,
        can_auto_install=True,
        mirror_fetcher=lambda _t: [],
        source_prober=slow_fail_probe,
    )
    checker.start(force=True)
    _wait_for(lambda: checker.status()["status"] == "update_available")
    checker.start_download()
    assert probing_started.wait(timeout=2.0)
    checker.cancel_download()
    release_probe.set()
    _wait_for(lambda: checker.status()["download"]["status"] == "idle")
    assert checker.status()["download"]["error_code"] is None


def test_remote_mode_blocks_all_mutating_update_endpoints_and_hides_cache_dir(monkeypatch, tmp_path: Path):
    checker = GitHubUpdateChecker(current_version="0.2.0", data_dir=tmp_path, can_auto_install=True)
    monkeypatch.setattr(server_app, "update_checker", checker)
    monkeypatch.setattr(server_app, "_REMOTE_MODE_OVERRIDE", True)
    client = TestClient(server_app.app)
    try:
        status_resp = client.get("/api/system/update-check")
        assert status_resp.status_code == 200
        assert status_resp.json()["cache_dir"] is None

        assert client.post("/api/system/update-check").status_code == 403
        assert client.put("/api/system/update/preferences", json={"auto_check": False}).status_code == 403
        assert client.post("/api/system/update/download/pause").status_code == 403
        assert client.post("/api/system/update/download/cancel").status_code == 403
        assert client.get("/api/system/update/reopen-project").status_code == 403
    finally:
        monkeypatch.setattr(server_app, "_REMOTE_MODE_OVERRIDE", None)


def test_stream_validated_get_rejects_http_downgrade_and_loopback_redirect():
    import httpx
    import pytest

    from bdf_studio.core.update_check import _stream_validated_get

    for bad_location in ("http://mirror.example/setup.exe", "https://127.0.0.1/internal"):
        def handler(request: httpx.Request, target: str = bad_location) -> httpx.Response:
            return httpx.Response(302, headers={"Location": target})

        with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            with pytest.raises(ValueError, match="Untrusted redirect"):
                with _stream_validated_get(client, "https://mirror.example/start", headers={}):
                    pass
