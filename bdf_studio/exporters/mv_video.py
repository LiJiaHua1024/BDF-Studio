"""Lyric-video (MV) export through the shared browser renderer.

The browser renderer in ``frontend/src/mv`` draws every frame on the GPU and encodes
H.264 with WebCodecs. This module serves that page from a short-lived loopback
server, launches a headless Chromium-family browser to run it, collects the encoded
bitstream (or PNG stills), and muxes the result with the project master in FFmpeg.

REST, CLI, and MCP all export through this one path, so a video always matches the
in-app preview.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from bdf_studio.core.models import Project
from bdf_studio.core.mv_scene import MvScene, mv_output_geometry, project_mv_scene
from bdf_studio.core.mv_timeline import build_mv_timeline
from bdf_studio.core.platform_utils import atomic_replace, subprocess_no_window_kwargs
from bdf_studio.exporters.master import _resolve as _resolve_media_path
from bdf_studio.exporters.master import export_master_wav

VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".m4v"}
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]


class MvRenderError(RuntimeError):
    """Raised when the browser renderer cannot produce output."""


def frontend_dist_dir() -> Path:
    custom = os.environ.get("BDF_STUDIO_FRONTEND_DIST", "").strip()
    dist = Path(custom).expanduser() if custom else _PACKAGE_ROOT / "frontend" / "dist"
    return dist


def _require_render_page() -> Path:
    dist = frontend_dist_dir()
    if not (dist / "mv-render.html").is_file():
        raise MvRenderError(
            f"MV renderer page not found at {dist / 'mv-render.html'}; build the frontend (npm run build in frontend/) "
            "or set BDF_STUDIO_FRONTEND_DIST"
        )
    return dist


def _browser_candidates() -> list[Path]:
    env = os.environ.get("BDF_STUDIO_BROWSER", "").strip()
    out: list[Path] = [Path(env)] if env else []
    if sys.platform == "win32":
        for root in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"), os.environ.get("LOCALAPPDATA")):
            if not root:
                continue
            out.append(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
            out.append(Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe")
    elif sys.platform == "darwin":
        out.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
        out.append(Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"))
        out.append(Path("/Applications/Chromium.app/Contents/MacOS/Chromium"))
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge", "microsoft-edge-stable"):
        found = shutil.which(name)
        if found:
            out.append(Path(found))
    cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or (Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" if sys.platform == "win32" else Path.home() / ".cache" / "ms-playwright"))
    if cache.is_dir():
        for exe in sorted(cache.glob("chromium-*/chrome-*/chrome*"), reverse=True):
            if exe.name in {"chrome", "chrome.exe"}:
                out.append(exe)
    return out


def find_browser() -> Path:
    for candidate in _browser_candidates():
        if candidate.is_file():
            return candidate
    raise MvRenderError(
        "no Chromium-family browser found for MV rendering; install Microsoft Edge, Google Chrome or Chromium, "
        "or set BDF_STUDIO_BROWSER to its executable"
    )


@dataclass
class _Job:
    token: str
    spec: dict[str, Any]
    assets: dict[str, Path]
    dist: Path
    workdir: Path
    chunks: dict[int, Path] = field(default_factory=dict)
    frames: dict[int, Path] = field(default_factory=dict)
    stills: dict[int, Path] = field(default_factory=dict)
    progress: tuple[int, int] = (0, 0)
    last_activity: float = field(default_factory=time.monotonic)
    done: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None
    error: str | None = None


def _make_handler(job: _Job) -> type[BaseHTTPRequestHandler]:
    prefix = f"/job/{job.token}/"

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: Any) -> None:  # silence stdlib logging
            return

        def _send(self, status: int, body: bytes, content_type: str = "application/octet-stream") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length > 0 else b""

        def do_GET(self) -> None:  # noqa: N802
            path = unquote(urlparse(self.path).path)
            job.last_activity = time.monotonic()
            if path.startswith(prefix):
                rest = path[len(prefix):]
                if rest == "spec":
                    self._send(200, json.dumps(job.spec, ensure_ascii=False).encode("utf-8"), "application/json")
                    return
                if rest.startswith("asset/"):
                    asset = job.assets.get(rest[len("asset/"):])
                    if asset is None or not asset.is_file():
                        self._send(404, b"missing asset", "text/plain")
                        return
                    ctype = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                    self._send(200, asset.read_bytes(), ctype)
                    return
                self._send(404, b"not found", "text/plain")
                return
            if path.startswith("/job/"):
                self._send(403, b"forbidden", "text/plain")
                return
            rel = "mv-render.html" if path in {"/", ""} else path.lstrip("/")
            target = (job.dist / rel).resolve()
            try:
                target.relative_to(job.dist.resolve())
            except ValueError:
                self._send(403, b"forbidden", "text/plain")
                return
            if not target.is_file():
                self._send(404, b"not found", "text/plain")
                return
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if target.suffix == ".js":
                ctype = "text/javascript"
            self._send(200, target.read_bytes(), ctype)

        def do_POST(self) -> None:  # noqa: N802
            path = unquote(urlparse(self.path).path)
            if not path.startswith(prefix):
                self._send(403, b"forbidden", "text/plain")
                return
            rest = path[len(prefix):]
            body = self._body()
            job.last_activity = time.monotonic()
            try:
                if rest.startswith("chunk/"):
                    seq = int(rest.split("/", 1)[1])
                    out = job.workdir / f"chunk_{seq:06d}.h264"
                    out.write_bytes(body)
                    job.chunks[seq] = out
                elif rest.startswith("frame/"):
                    index = int(rest.split("/", 1)[1])
                    out = job.workdir / f"frame_{index:06d}.png"
                    out.write_bytes(body)
                    job.frames[index] = out
                elif rest.startswith("still/"):
                    index = int(rest.split("/", 1)[1])
                    out = job.workdir / f"still_{index:04d}.png"
                    out.write_bytes(body)
                    job.stills[index] = out
                elif rest == "progress":
                    data = json.loads(body or b"{}")
                    job.progress = (int(data.get("frame", 0)), int(data.get("total", 0)))
                elif rest == "done":
                    job.result = json.loads(body or b"{}")
                    job.done.set()
                elif rest == "error":
                    job.error = body.decode("utf-8", "replace")[:4000] or "renderer error"
                    job.done.set()
                else:
                    self._send(404, b"not found", "text/plain")
                    return
            except (ValueError, OSError) as exc:
                self._send(400, str(exc).encode("utf-8"), "text/plain")
                return
            self._send(200, b"ok", "text/plain")

    return Handler


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        # The browser is killed as soon as a job finishes; dropped keep-alive sockets are expected.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15, **subprocess_no_window_kwargs())
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _browser_launch_args(
    browser: Path,
    *,
    profile: Path,
    url: str,
    width: int,
    height: int,
    platform: str | None = None,
    software_gl: bool = False,
) -> list[str]:
    """Build the headless Chromium command line for one MV render job.

    Linux runners (Ubuntu 24.04 AppArmor userns restrictions, containers) cannot
    start the sandboxed renderer, so they need --no-sandbox and a shared-memory
    friendly /dev/shm mode. Windows and macOS keep the default sandbox.

    Chromium 137+ disables SwiftShader WebGL2 by default, so machines without a
    physical GPU (Linux CI, VMs, remote desktops) need software_gl=True to get a
    WebGL2 context through ANGLE/SwiftShader.
    """
    plat = sys.platform if platform is None else platform
    args = [
        str(browser),
        "--headless=new",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-sync",
        "--disable-background-networking",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
        "--mute-audio",
        "--hide-scrollbars",
        f"--window-size={max(320, min(width, 3840))},{max(240, min(height, 3840))}",
    ]
    if plat.startswith("linux"):
        args.extend(["--no-sandbox", "--disable-dev-shm-usage"])
    if software_gl:
        args.extend(["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    args.extend([f"--user-data-dir={profile}", url])
    return args


def _sanitize_browser_stderr(raw: str, *, profile: Path, workdir: Path) -> str:
    """Strip local absolute paths from browser stderr before surfacing it in errors."""
    text = raw.replace(str(profile), "<profile>").replace(str(workdir), "<workdir>")
    for home in {str(Path.home()), str(Path.home()).replace("\\", "/"), str(Path.home()).replace("\\", "\\\\")}:
        if home:
            text = text.replace(home, "~")
    text = re.sub(r"~[/\\][^\s\"']+", "<path>", text)
    text = re.sub(r"[A-Za-z]:\\[^\s\"']+", "<path>", text)
    text = re.sub(r"(?<![\w.])/(?:home|Users|tmp|var|mnt|root|opt)/[^\s\"']+", "<path>", text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return " | ".join(lines[-8:])[:1000]


def _browser_stderr_summary(log_path: Path, *, profile: Path, workdir: Path, max_bytes: int = 65536) -> str:
    try:
        if not log_path.is_file():
            return ""
        size = log_path.stat().st_size
        with log_path.open("rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
            raw = handle.read(max_bytes).decode("utf-8", "replace")
    except OSError:
        return ""
    return _sanitize_browser_stderr(raw, profile=profile, workdir=workdir)


_SOFTWARE_GL_ENV = "BDF_STUDIO_MV_SOFTWARE_GL"
_FORCE_FRAME_FALLBACK_ENV = "BDF_STUDIO_MV_FORCE_FRAME_FALLBACK"
_WEBGL2_UNAVAILABLE = "webgl2 is not available"


def _software_gl_from_env() -> bool:
    return os.environ.get(_SOFTWARE_GL_ENV, "").strip().lower() in {"1", "true", "yes"}


def _force_frame_fallback_from_env() -> bool:
    return os.environ.get(_FORCE_FRAME_FALLBACK_ENV, "").strip().lower() in {"1", "true", "yes"}


def _clear_render_fragments(workdir: Path) -> None:
    """Drop the temp files a failed attempt left behind, keeping the caller's inputs."""
    for pattern in ("chunk_*.h264", "still_*.png", "frame_*.png", "browser_stderr.log"):
        for path in workdir.glob(pattern):
            try:
                path.unlink()
            except OSError:
                pass


def _run_browser_job(
    spec: dict[str, Any],
    assets: dict[str, Path],
    workdir: Path,
    *,
    idle_timeout: float = 90.0,
    progress: Callable[[int, int], None] | None = None,
) -> _Job:
    """Run one render job, retrying once with software WebGL2 when the machine has no GPU.

    Setting BDF_STUDIO_MV_SOFTWARE_GL=1 starts directly on the SwiftShader path.
    Only a WebGL2 context failure triggers the retry.
    """
    software_gl = _software_gl_from_env()
    try:
        return _run_browser_job_once(
            spec, assets, workdir, idle_timeout=idle_timeout, progress=progress, software_gl=software_gl
        )
    except MvRenderError as exc:
        if software_gl or _WEBGL2_UNAVAILABLE not in str(exc).lower():
            raise
    _clear_render_fragments(workdir)
    return _run_browser_job_once(spec, assets, workdir, idle_timeout=idle_timeout, progress=progress, software_gl=True)


def _run_browser_job_once(
    spec: dict[str, Any],
    assets: dict[str, Path],
    workdir: Path,
    *,
    idle_timeout: float,
    progress: Callable[[int, int], None] | None,
    software_gl: bool,
) -> _Job:
    dist = _require_render_page()
    browser = find_browser()
    job = _Job(token=secrets.token_urlsafe(18), spec=spec, assets=assets, dist=dist, workdir=workdir)
    server = _QuietServer(("127.0.0.1", 0), _make_handler(job))
    thread = threading.Thread(target=server.serve_forever, name="mv-render-server", daemon=True)
    thread.start()
    port = server.server_address[1]
    profile = Path(tempfile.mkdtemp(prefix="bdf-mv-browser-"))
    width, height = spec["width"], spec["height"]
    args = _browser_launch_args(
        browser,
        profile=profile,
        url=f"http://127.0.0.1:{port}/mv-render.html?job={job.token}",
        width=width,
        height=height,
        software_gl=software_gl,
    )
    stderr_log = workdir / "browser_stderr.log"
    proc: subprocess.Popen | None = None
    try:
        with stderr_log.open("wb") as stderr_handle:
            try:
                popen_kwargs: dict[str, Any] = dict(
                    stdout=subprocess.DEVNULL, stderr=stderr_handle, **subprocess_no_window_kwargs()
                )
                if sys.platform != "win32":
                    popen_kwargs["start_new_session"] = True
                proc = subprocess.Popen(args, **popen_kwargs)
                last_reported = -1
                while not job.done.wait(0.25):
                    if progress and job.progress[0] != last_reported:
                        last_reported = job.progress[0]
                        progress(*job.progress)
                    if proc.poll() is not None:
                        summary = _browser_stderr_summary(stderr_log, profile=profile, workdir=workdir)
                        detail = f"\nbrowser stderr (sanitized tail): {summary}" if summary else ""
                        raise MvRenderError(f"browser exited early with code {proc.returncode} before the MV render finished{detail}")
                    if time.monotonic() - job.last_activity > idle_timeout:
                        raise MvRenderError(f"MV renderer made no progress for {idle_timeout:.0f}s")
                if job.error:
                    # job.error is embedded verbatim so _run_browser_job can spot the WebGL2 fallback trigger.
                    raise MvRenderError(f"MV renderer failed: {job.error}")
                return job
            finally:
                if proc is not None:
                    _kill_tree(proc)
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(profile, ignore_errors=True)


def _scene_assets(scene: MvScene) -> tuple[dict[str, Path], dict[str, Any], Path | None]:
    files: dict[str, Path] = {}
    urls: dict[str, Any] = {}
    cover_path: Path | None = None
    if scene.cover:
        cover_path = _resolve_media_path(scene.cover)
        if cover_path.is_file():
            files["cover"] = cover_path
            urls["cover"] = "asset/cover"
        else:
            cover_path = None
    if scene.background_media:
        media = _resolve_media_path(scene.background_media)
        if media.is_file():
            files["background"] = media
            urls["background"] = "asset/background"
            urls["backgroundKind"] = "video" if media.suffix.lower() in VIDEO_SUFFIXES else "image"
    return files, urls, cover_path


def mv_render_inputs(project: Project, scene: MvScene | None = None, master_wav: Path | None = None) -> tuple[MvScene, dict[str, Any], dict[str, Path], dict[str, Any]]:
    """Scene, timeline, asset files and relative asset URLs for one project."""
    scene = scene or project_mv_scene(project)
    files, urls, cover_path = _scene_assets(scene)
    timeline = build_mv_timeline(project, master_wav=master_wav, cover_path=cover_path, title=scene.title, artist=scene.artist)
    return scene, timeline, files, urls


def _bitrate(width: int, height: int, fps: int) -> int:
    pixels = width * height
    base = 12_000_000 * pixels / (1920 * 1080)
    return int(max(4_000_000, min(60_000_000, base * (1.5 if fps > 30 else 1.0))))


def export_mv_video(
    project: Project,
    output_path: Path,
    *,
    master_wav: Path | None = None,
    scene: MvScene | None = None,
    start_seconds: float = 0.0,
    duration_seconds: float | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Render the project's MV to MP4 (H.264 + AAC) through the browser renderer."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bdf-mv-export-", dir=output_path.parent) as temporary:
        work = Path(temporary)
        wav = master_wav
        if wav is None:
            wav = work / "master.wav"
            export_master_wav(project, wav)
        scene, timeline, files, urls = mv_render_inputs(project, scene, wav)
        width, height = mv_output_geometry(scene)
        total = float(timeline["duration"])
        start = max(0.0, min(float(start_seconds), max(0.0, total - 0.05)))
        duration = total - start if duration_seconds is None else max(0.05, min(float(duration_seconds), total - start))
        spec = {
            "mode": "video",
            "scene": scene.model_dump(),
            "timeline": timeline,
            "width": width,
            "height": height,
            "fps": scene.fps,
            "start": start,
            "duration": duration,
            "bitrate": _bitrate(width, height, scene.fps),
            "forceFrameFallback": _force_frame_fallback_from_env(),
        }
        job = _run_browser_job_with_assets(spec, files, urls, work, progress=progress, idle_timeout=max(90.0, duration * 0.5))
        staged = work / "mv.mp4"
        if job.chunks:
            bitstream = work / "video.h264"
            with bitstream.open("wb") as out:
                for seq in sorted(job.chunks):
                    out.write(job.chunks[seq].read_bytes())
            cmd = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-fflags", "+genpts", "-r", str(scene.fps), "-f", "h264", "-i", str(bitstream),
                "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(wav),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "320k",
                "-t", f"{duration:.3f}",
                "-movflags", "+faststart",
                "-metadata", f"title={timeline.get('title') or project.title}",
                str(staged),
            ]
        elif job.frames:
            expected = max(1, int(duration * scene.fps + 0.5))
            if len(job.frames) != expected or sorted(job.frames) != list(range(expected)):
                raise MvRenderError(f"MV renderer returned {len(job.frames)} of {expected} PNG frames")
            cmd = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-framerate", str(scene.fps), "-i", str(work / "frame_%06d.png"),
                "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(wav),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "18",
                "-c:a", "aac", "-b:a", "320k",
                "-t", f"{duration:.3f}",
                "-movflags", "+faststart",
                "-metadata", f"title={timeline.get('title') or project.title}",
                str(staged),
            ]
        else:
            raise MvRenderError("MV renderer produced no video data")
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, **subprocess_no_window_kwargs())
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MvRenderError(f"ffmpeg MV mux failed: {exc}") from exc
        if result.returncode != 0 or not staged.exists() or staged.stat().st_size < 1000:
            raise MvRenderError(f"ffmpeg MV mux failed:\n{(result.stderr or result.stdout)[-2000:]}")
        atomic_replace(staged, output_path)
    return output_path


def _run_browser_job_with_assets(
    spec: dict[str, Any],
    files: dict[str, Path],
    urls: dict[str, Any],
    workdir: Path,
    **kwargs: Any,
) -> _Job:
    # Asset URLs stay relative ("asset/cover"); the page resolves them against its
    # `/job/<token>/` prefix because the token only exists once the job starts.
    spec = dict(spec)
    spec["assets"] = dict(urls)
    return _run_browser_job(spec, files, workdir, **kwargs)


def render_mv_stills(
    project: Project,
    times: list[float],
    output_dir: Path,
    *,
    master_wav: Path | None = None,
    scene: MvScene | None = None,
    prefix: str = "mv",
) -> list[Path]:
    """Render PNG stills at the given song times (seconds) through the browser renderer."""
    if not times:
        raise ValueError("at least one still time is required")
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bdf-mv-stills-") as temporary:
        work = Path(temporary)
        wav = master_wav
        if wav is None:
            wav = work / "master.wav"
            export_master_wav(project, wav)
        scene, timeline, files, urls = mv_render_inputs(project, scene, wav)
        width, height = mv_output_geometry(scene)
        spec = {
            "mode": "stills",
            "scene": scene.model_dump(),
            "timeline": timeline,
            "width": width,
            "height": height,
            "fps": scene.fps,
            "start": float(times[0]),
            "duration": 0.0,
            "times": [max(0.0, float(t)) for t in times],
            "bitrate": 0,
        }
        job = _run_browser_job_with_assets(spec, files, urls, work, idle_timeout=60.0)
        out: list[Path] = []
        for index in range(len(times)):
            src = job.stills.get(index)
            if src is None:
                raise MvRenderError(f"MV renderer returned no still for t={times[index]}")
            dest = output_dir / f"{prefix}_{index:02d}_{times[index]:07.2f}s.png"
            atomic_replace(src, dest)
            out.append(dest)
    return out
