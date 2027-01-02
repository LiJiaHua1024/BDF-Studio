"""v0.1.1 polish + design-closure regression suite.

Covers the seven launch-day fixes (V011_POLISH_FIX_BRIEF.md) and the A/B/C follow-up
adjustments (V011_POLISH_ADDENDUM_BRIEF.md):

1. project library row overflow menu (CSS overlay, viewport-fixed placement, star highlight)
2. single-flight project transitions, blank-project no-op guard, 400 ms create cooldown,
   auto-numbered blank titles and lightweight toasts
3. built-in template entry ("Open Studio Demo" browses the 4 starter templates) and pure
   zh/en track + clip names per UI locale (addendum A/C)
4. global key/scale pills (12 scales, no clipping, localized labels)
5. splash copy + FastAPI lifespan + non-blocking /api/health
6. zh-CN middle dot removal (frontend gate lives in npm test)
7. GitHub Actions node24 action majors

Browser tests run against the production bundle (frontend/dist) in real headless
Chrome and write artifacts/qa_runs/v011_polish/dom_geometry_audit.json plus closeup
crops under artifacts/qa_runs/v011_polish/closeups/.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
AUDIT_DIR = ROOT / "artifacts" / "qa_runs" / "v011_polish"
CLOSEUP_DIR = AUDIT_DIR / "closeups"
TILES_DIR = CLOSEUP_DIR / "tiles"
AUDIT_FILE = AUDIT_DIR / "dom_geometry_audit.json"

SPLASH_HTML = ROOT / "src-tauri" / "splash" / "index.html"
CHROME_TIMEOUT_MS = 9000

FINAL_CLOSEUPS = (
    "01_project_library_menu_and_templates_closeup.png",
    "02_global_key_scale_closeup.png",
    "03_splash_closeup.png",
    "04_welcome_card_and_blank_toast_closeup.png",
)


@pytest.fixture(scope="session", autouse=True)
def _fresh_v011_audit_artifacts():
    """Start every pytest session from a clean audit file, tile directory and closeup
    set so no previous run's sections or crops can leak into the current evidence."""
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    if AUDIT_FILE.exists():
        AUDIT_FILE.unlink()
    if TILES_DIR.exists():
        for item in sorted(TILES_DIR.glob("*.png")):
            item.unlink()
    for name in FINAL_CLOSEUPS:
        stale = CLOSEUP_DIR / name
        if stale.exists():
            stale.unlink()
    yield


def _chrome_executable() -> Path:
    return Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())


def _require_production_build() -> None:
    if not (ROOT / "frontend" / "dist" / "index.html").exists():
        pytest.skip("frontend production build required")


def _merge_audit(section: str, payload: dict) -> None:
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    current: dict = {}
    if AUDIT_FILE.exists():
        try:
            current = json.loads(AUDIT_FILE.read_text(encoding="utf-8"))
        except Exception:
            current = {}
    current[section] = payload
    AUDIT_FILE.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")


def _headers() -> dict[str, str]:
    return loopback_auth_headers()


def _wait_health(base: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError(f"server did not start at {base}")


class StudioServer:
    """Isolated BDF Studio server bound to a private data dir and port."""

    def __init__(self, tmp_path: Path, port: int):
        self.tmp_path = tmp_path
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.process: subprocess.Popen | None = None

    def __enter__(self) -> StudioServer:
        env = os.environ.copy()
        env["BDF_STUDIO_DATA_DIR"] = str(self.tmp_path / "data")
        env["BDF_STUDIO_PORT"] = str(self.port)
        env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
        env["PYTHONUTF8"] = "1"
        self.process = subprocess.Popen(
            [sys.executable, "-m", "bdf_studio.server.app"],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _wait_health(self.base)
        # Make sure the production bundle itself is being served before any browser navigates.
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                if httpx.get(f"{self.base}/", timeout=1.0, headers=_headers()).status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError(f"frontend bundle not served at {self.base}/")
        return self

    def __exit__(self, *_exc) -> None:
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
            self.process = None

    def create_project(self, title: str) -> dict:
        response = httpx.post(f"{self.base}/api/projects", json={"title": title}, headers=_headers(), timeout=10)
        response.raise_for_status()
        return response.json()

    def create_studio_demo(self) -> dict:
        response = httpx.post(f"{self.base}/api/projects/studio-demo", headers=_headers(), timeout=20)
        response.raise_for_status()
        return response.json()

    def project(self, project_id: str) -> dict:
        response = httpx.get(f"{self.base}/api/projects/{project_id}", headers=_headers(), timeout=10)
        response.raise_for_status()
        return response.json()

    def projects(self) -> list[dict]:
        response = httpx.get(f"{self.base}/api/projects", headers=_headers(), timeout=10)
        response.raise_for_status()
        return response.json()


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.1) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def _clip_names(project: dict) -> list[str]:
    """Flatten vocal/MIDI clip names from an API project payload (track order preserved)."""
    names: list[str] = []
    for track in project.get("tracks", []):
        for clip in list(track.get("vocal_clips", [])) + list(track.get("midi_clips", [])):
            names.append(str(clip.get("name", "")))
    return names


def _open_page(
    browser,
    base: str,
    *,
    lang: str | None = "zh-CN",
    init_scripts: list[str] | None = None,
    dismiss_welcome: bool = True,
):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN" if lang == "zh-CN" else "en-US")
    page = context.new_page()
    errors: list[str] = []
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    if dismiss_welcome:
        page.add_init_script("localStorage.setItem('bdf_studio_first_run_template_welcome_dismissed', '1')")
    for script in init_scripts or []:
        page.add_init_script(script)
    url = base + ("/?lang=" + lang if lang else "/")
    # Boot is gated by the SSE stream and background health probes, so "networkidle" can
    # starve; wait for the real UI anchors instead. A cold headless Chrome occasionally
    # stalls the very first navigation, so retry the page load a couple of times.
    page.set_default_navigation_timeout(15000)
    last_error: Exception | None = None
    for _attempt in range(3):
        try:
            page.goto(url, wait_until="domcontentloaded")
            last_error = None
            break
        except Exception as error:  # pragma: no cover - environment flake guard
            last_error = error
            page.wait_for_timeout(400)
    if last_error is not None:
        raise last_error
    if dismiss_welcome:
        page.wait_for_selector(".title-input", timeout=CHROME_TIMEOUT_MS)
        page.wait_for_function("() => Boolean(document.querySelector('.project-select')?.value)", timeout=CHROME_TIMEOUT_MS)
        page.wait_for_timeout(400)
    return context, page, errors


def _open_manager(page) -> None:
    if page.locator(".project-manager-popover").count() == 0:
        page.locator(".project-action").click()
        page.wait_for_selector(".project-manager-popover", timeout=CHROME_TIMEOUT_MS)


def _open_projects_tab(page) -> None:
    """Open the library and make sure the project list tab is active (the tab choice persists across opens)."""
    _open_manager(page)
    if page.locator(".project-manager-row").count() == 0:
        page.locator(".project-manager-tab").nth(0).click()
        page.wait_for_selector(".project-manager-row", timeout=CHROME_TIMEOUT_MS)


def _close_manager(page) -> None:
    if page.locator(".project-manager-popover").count() > 0:
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('.project-manager-popover')", timeout=3000)


def _open_template_via_library(page, template_id: str, expected_title: str) -> None:
    """Addendum A: Open Studio Demo only switches the library to its templates tab."""
    _open_manager(page)
    page.locator("[data-testid='open-studio-demo-button']").click()
    page.wait_for_selector(".template-builtin-row", timeout=5000)
    page.locator(".template-builtin-row[data-builtin-template-id='" + template_id + "'] .template-instantiate-button").click()
    assert _wait_until(lambda: page.locator(".title-input").input_value() == expected_title), page.locator(".title-input").input_value()


def _clip_union(page, selectors: list[str], pad: int = 14) -> dict:
    rects = page.evaluate(
        """(selectors) => selectors.map(sel => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            if (!r.width || !r.height) return null;
            return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
        }).filter(Boolean)""",
        selectors,
    )
    assert rects, f"no visible element for {selectors}"
    viewport = page.viewport_size or {"width": 1440, "height": 900}
    left = max(0.0, min(r["left"] for r in rects) - pad)
    top = max(0.0, min(r["top"] for r in rects) - pad)
    right = min(float(viewport["width"]), max(r["right"] for r in rects) + pad)
    bottom = min(float(viewport["height"]), max(r["bottom"] for r in rects) + pad)
    clip = {"x": round(left), "y": round(top), "width": round(right - left), "height": round(bottom - top)}
    assert clip["width"] > 40 and clip["height"] > 40, f"degenerate clip {clip}"
    return clip


def _shot(page, path: Path, selectors: list[str]) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    clip = _clip_union(page, selectors)
    page.screenshot(path=str(path), clip=clip)
    return clip


def _shot_region(page, path: Path, rect: dict, pad: int = 10) -> dict:
    viewport = page.viewport_size or {"width": 1440, "height": 900}
    left = max(0.0, rect["left"] - pad)
    top = max(0.0, rect["top"] - pad)
    right = min(float(viewport["width"]), rect["right"] + pad)
    bottom = min(float(viewport["height"]), rect["bottom"] + pad)
    clip = {"x": round(left), "y": round(top), "width": round(right - left), "height": round(bottom - top)}
    assert clip["width"] > 40 and clip["height"] > 40, f"degenerate clip {clip}"
    path.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(path), clip=clip)
    return clip


def _compose_montage(tiles: list[tuple[Path, str]], out_path: Path) -> None:
    from PIL import Image, ImageDraw

    out_path.parent.mkdir(parents=True, exist_ok=True)
    images = [(Image.open(path).convert("RGB"), caption) for path, caption in tiles]
    columns = 2
    rows = (len(images) + 1) // 2
    col_widths = [0] * columns
    row_heights = [0] * rows
    for index, (image, _caption) in enumerate(images):
        col = index % columns
        row = index // columns
        col_widths[col] = max(col_widths[col], image.width)
        row_heights[row] = max(row_heights[row], image.height)
    pad = 18
    caption_height = 26
    total_width = pad + sum(width + pad for width in col_widths)
    total_height = pad + sum(height + caption_height + pad for height in row_heights)
    canvas = Image.new("RGB", (total_width, total_height), (14, 18, 26))
    draw = ImageDraw.Draw(canvas)
    y = pad
    for row in range(rows):
        x = pad
        for col in range(columns):
            index = row * columns + col
            if index >= len(images):
                x += col_widths[col] + pad
                continue
            image, caption = images[index]
            draw.text((x, y), caption, fill=(180, 198, 224))
            canvas.paste(image, (x, y + caption_height))
            x += col_widths[col] + pad
        y += row_heights[row] + caption_height + pad
    canvas.save(out_path)


def _stack_images(tiles: list[tuple[Path, str]], out_path: Path) -> None:
    from PIL import Image, ImageDraw

    out_path.parent.mkdir(parents=True, exist_ok=True)

    def _open(item):
        if isinstance(item, Image.Image):
            return item.convert("RGB")
        return Image.open(item).convert("RGB")

    images = [(_open(path), caption) for path, caption in tiles]
    pad = 18
    caption_height = 26
    width = pad + max(image.width for image, _ in images) + pad
    height = pad + sum(image.height + caption_height + pad for image, _ in images)
    canvas = Image.new("RGB", (width, height), (14, 18, 26))
    draw = ImageDraw.Draw(canvas)
    y = pad
    for image, caption in images:
        draw.text((pad, y), caption, fill=(180, 198, 224))
        canvas.paste(image, (pad, y + caption_height))
        y += image.height + caption_height + pad
    canvas.save(out_path)


TRACK_HEADER_METRICS_JS = """() => {
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  const seen = new Map();
  for (const row of Array.from(document.querySelectorAll('.track-list [data-track-id]'))) {
    const input = row.querySelector('.track-name');
    if (!input) continue;
    const trackId = row.getAttribute('data-track-id');
    if (seen.has(trackId)) continue;
    const style = getComputedStyle(input);
    ctx.font = style.fontStyle + ' ' + style.fontWeight + ' ' + style.fontSize + ' ' + style.fontFamily;
    const textWidth = ctx.measureText(input.value).width;
    const rect = input.getBoundingClientRect();
    seen.set(trackId, {
      track_id: trackId,
      name: input.value,
      title_attr: input.getAttribute('title'),
      text_width_px: textWidth,
      input_width_px: rect.width,
      client_width_px: input.clientWidth,
      fits: textWidth <= input.clientWidth + 0.5,
    });
  }
  return Array.from(seen.values());
}"""


def _track_header_metrics(page) -> list[dict]:
    rows = page.evaluate(TRACK_HEADER_METRICS_JS)
    assert rows, "no track header name inputs found"
    return rows


# --------------------------------------------------------------------------
# Fix 5 / Fix 7: fast, browser-free checks
# --------------------------------------------------------------------------

def test_splash_copy_has_no_middle_dot_dev_jargon_or_hard_word_breaks():
    html = SPLASH_HTML.read_text(encoding="utf-8")
    assert "·" not in html, "splash must not use the middle dot separator"
    assert "默认静默折叠" not in html
    assert "word-break: break-all" not in html
    assert "overflow-wrap: break-word" in html
    assert "word-break: normal" in html
    assert "查看技术日志 / View Technical Logs" in html
    assert "AI 歌声合成与多轨音乐工作站" in html
    assert "AI Singing &amp; Multi-track Music Workstation" in html


def test_fastapi_lifespan_replaces_deprecated_on_event_hooks(tmp_path):
    import inspect

    import bdf_studio.server.app as app_module

    source = inspect.getsource(app_module)
    assert "on_event(" not in source, "FastAPI on_event hooks must be migrated to lifespan"
    assert "lifespan=lifespan" in source
    assert callable(app_module.lifespan)
    # The historical coroutine names stay importable for scripts and unit tests.
    assert inspect.iscoroutinefunction(app_module.recover_interrupted_render_jobs)
    assert inspect.iscoroutinefunction(app_module.shutdown_render_queue)

    probe = (
        "import json, warnings\n"
        "warnings.simplefilter('always')\n"
        "with warnings.catch_warnings(record=True) as caught:\n"
        "    warnings.simplefilter('always')\n"
        "    import bdf_studio.server.app as app_module\n"
        "    from fastapi.testclient import TestClient\n"
        "    with TestClient(app_module.app) as client:\n"
        "        response = client.get('/api/health')\n"
        "    hits = [str(w.message) for w in caught if 'on_event is deprecated' in str(w.message)]\n"
        "print(json.dumps({'status': response.status_code, 'deprecations': hits}))\n"
    )
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "lifespan-data")
    env["PYTHONUTF8"] = "1"
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["status"] == 200
    assert payload["deprecations"] == [], payload["deprecations"]


def test_health_endpoint_never_blocks_on_a_cold_vram_probe(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from bdf_studio.engines.vram import vram_manager
    from bdf_studio.server import app as server_app

    class SlowVram:
        budget_gb = vram_manager.budget_gb

        def __init__(self) -> None:
            self.calls = 0

        def available_gb(self) -> float:
            self.calls += 1
            time.sleep(0.6)
            return 3.25

    slow = SlowVram()
    monkeypatch.setattr(vram_manager, "available_gb", slow.available_gb)
    monkeypatch.setattr(vram_manager, "_cached_available_gb", None)
    monkeypatch.setattr(vram_manager, "_cached_available_at", 0.0)
    monkeypatch.setattr(vram_manager, "_probe_event", None)
    monkeypatch.setenv("BDF_STUDIO_HEALTH_NONCE", "v011-nonce")
    monkeypatch.setattr(server_app, "DATA", tmp_path / "health-data")

    client = TestClient(server_app.app)
    started = time.perf_counter()
    first = client.get("/api/health")
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    assert first.status_code == 200
    assert elapsed_ms < 100.0, f"/api/health took {elapsed_ms:.1f} ms on a cold VRAM probe"
    body = first.json()
    assert set(body) >= {"ok", "service", "fixture_mode", "vram"}
    assert body["ok"] is True
    assert body["service"] == "bdf-studio"
    assert body["health_nonce"] == "v011-nonce"
    assert set(body["vram"]) == {"budget_gb", "available_gb", "active", "last_engine", "resident_hooks"}
    assert body["vram"]["available_gb"] == vram_manager.budget_gb, "cold probe must fall back to budget instead of blocking"

    deadline = time.time() + 4.0
    while time.time() < deadline and vram_manager._cached_available_gb != 3.25:
        time.sleep(0.05)
    assert vram_manager._cached_available_gb == 3.25, "background probe must warm the cache once it finishes"
    second = client.get("/api/health")
    assert second.json()["vram"]["available_gb"] == 3.25
    assert slow.calls == 1


def test_github_workflows_target_node24_action_majors():
    yaml = pytest.importorskip("yaml")

    expected = {
        "actions/checkout@v7",
        "actions/setup-node@v7",
        "actions/setup-python@v7",
        "actions/upload-artifact@v7",
        "actions/download-artifact@v8",
    }
    forbidden = (
        "actions/checkout@v4",
        "actions/setup-node@v4",
        "actions/setup-python@v5",
        "actions/upload-artifact@v4",
        "actions/download-artifact@v4",
    )
    for name in ("ci.yml", "release.yml"):
        path = ROOT / ".github" / "workflows" / name
        text = path.read_text(encoding="utf-8")
        assert yaml.safe_load(text) is not None
        for old in forbidden:
            assert old not in text, f"{name} still references {old}"
        assert "Swatinem/rust-cache@v2" in text or name == "ci.yml"
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    combined_refs = {ref.strip() for text in (ci, release) for ref in expected if ref in text}
    assert combined_refs == expected
    assert "dtolnay/rust-toolchain@stable" in ci and "dtolnay/rust-toolchain@stable" in release
    assert "Swatinem/rust-cache@v2" in ci and "Swatinem/rust-cache@v2" in release


def test_builtin_template_license_has_no_middle_dot():
    from bdf_studio.core.builtin_templates import TEMPLATE_LICENSE, builtin_project_template_catalog

    assert "·" not in TEMPLATE_LICENSE
    assert all("·" not in item["license_label"] for item in builtin_project_template_catalog())


# --------------------------------------------------------------------------
# Fix 1: project library row overflow menu, viewport-fixed placement, star highlight
# --------------------------------------------------------------------------

ROW_MENU_METRICS_JS = """() => {
  const menu = document.querySelector('.project-row-menu');
  if (!menu) return null;
  const style = getComputedStyle(menu);
  const items = Array.from(menu.querySelectorAll('[role="menuitem"]')).map(item => {
    const r = item.getBoundingClientRect();
    const icon = item.querySelector('svg');
    const label = item.querySelector('span');
    const iconRect = icon ? icon.getBoundingClientRect() : null;
    const labelRect = label ? label.getBoundingClientRect() : null;
    return {
      label: (label ? label.textContent : '').trim(),
      top: r.top, bottom: r.bottom, left: r.left, right: r.right,
      iconRight: iconRect ? iconRect.right : null,
      labelLeft: labelRect ? labelRect.left : null,
      iconTextGap: iconRect && labelRect ? labelRect.left - iconRect.right : null,
    };
  });
  const r = menu.getBoundingClientRect();
  const separator = menu.querySelector('.project-row-menu-sep');
  const sepRect = separator ? separator.getBoundingClientRect() : null;
  return {
    parentTag: menu.parentElement ? menu.parentElement.tagName : null,
    parentClass: menu.parentElement ? menu.parentElement.className : null,
    scrollHeight: menu.scrollHeight,
    clientHeight: menu.clientHeight,
    position: style.position,
    zIndex: style.zIndex,
    flexDirection: style.flexDirection,
    background: style.backgroundColor,
    boxShadow: style.boxShadow,
    domInsideScrollList: Boolean(menu.closest('.project-manager-list')),
    rect: { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height },
    separatorHeight: sepRect ? sepRect.height : null,
    items,
    viewport: { width: window.innerWidth, height: window.innerHeight },
  };
}"""


def _wait_row_menu_open(page):
    page.wait_for_selector(".project-row-menu", timeout=3000)
    page.wait_for_function(
        """() => {
            const menu = document.querySelector('.project-row-menu');
            if (!menu) return false;
            const style = getComputedStyle(menu);
            const rect = menu.getBoundingClientRect();
            return style.visibility === 'visible' && rect.height > 40 && rect.top >= 0 && rect.left >= 0;
        }""",
        timeout=3000,
    )


def test_project_library_row_menu_overlay_geometry_and_star_highlight(tmp_path):
    _require_production_build()
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = _chrome_executable()
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    tiles: list[tuple[Path, str]] = []
    with StudioServer(tmp_path, 8863) as server:
        for index in range(8):
            server.create_project(f"工程库条目 {index + 1:02d}")
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                context, page, errors = _open_page(browser, server.base)
                page.locator(".project-action").click()
                page.wait_for_selector(".project-manager-popover", timeout=CHROME_TIMEOUT_MS)
                page.wait_for_selector(".project-manager-row", timeout=CHROME_TIMEOUT_MS)
                assert page.locator(".project-manager-row").count() >= 8

                first_row = page.locator(".project-manager-row").first
                width_before = first_row.locator(".project-open-button").evaluate("el => el.getBoundingClientRect().width")
                first_row.locator(".project-more-btn").click()
                _wait_row_menu_open(page)
                width_after = first_row.locator(".project-open-button").evaluate("el => el.getBoundingClientRect().width")
                assert abs(width_after - width_before) <= 1.0, f"opening the row menu squeezed the project button: {width_before} -> {width_after}"

                top_metrics = page.evaluate(ROW_MENU_METRICS_JS)
                assert top_metrics is not None
                assert "project-row-more-wrap" in (top_metrics["parentClass"] or ""), top_metrics
                assert top_metrics["position"] == "fixed", "row menu must be viewport-fixed so the list never clips it"
                assert top_metrics["zIndex"] not in ("auto", "")
                assert top_metrics["flexDirection"] == "column"
                assert top_metrics["scrollHeight"] <= top_metrics["clientHeight"] + 1
                assert top_metrics["boxShadow"] not in ("none", "")
                assert top_metrics["background"] not in ("rgba(0, 0, 0, 0)", "transparent")
                items = top_metrics["items"]
                assert [item["label"] for item in items] == ["编辑标签", "编辑目录", "复制工程", "删除"]
                assert len(items) == 4
                tops = [item["top"] for item in items]
                assert all(tops[i + 1] > tops[i] for i in range(len(tops) - 1)), f"menu items must stack vertically: {tops}"
                for previous, current in zip(items, items[1:], strict=False):
                    assert previous["bottom"] <= current["top"] + 0.01, f"menu items overlap: {previous} / {current}"
                for item in items:
                    assert item["iconTextGap"] is not None and item["iconTextGap"] >= 4.0, f"icon/text gap too small: {item}"
                assert top_metrics["separatorHeight"] is not None and abs(top_metrics["separatorHeight"] - 1) <= 0.6

                _shot(page, TILES_DIR / "01a_row_menu_open.png", [".project-manager-popover", ".project-row-menu"])
                tiles.append((TILES_DIR / "01a_row_menu_open.png", "A: row ... menu open (first row)"))

                # Escape closes only the row menu, not the whole project library.
                page.keyboard.press("Escape")
                page.wait_for_function("() => !document.querySelector('.project-row-menu')", timeout=3000)
                assert page.locator(".project-manager-popover").count() == 1, "Escape must not close the project library while a row menu is open"

                # Blank click inside the popover closes the row menu but keeps the library open.
                first_row.locator(".project-more-btn").click()
                _wait_row_menu_open(page)
                page.locator(".popover-header strong").click()
                page.wait_for_function("() => !document.querySelector('.project-row-menu')", timeout=3000)
                assert page.locator(".project-manager-popover").count() == 1

                # Bottom row: the menu must stay inside the viewport and never be clipped by the scroll list.
                page.evaluate("() => { const list = document.querySelector('.project-manager-list'); list.scrollTop = list.scrollHeight; }")
                page.wait_for_timeout(150)
                bottom_row = page.locator(".project-manager-row").last
                bottom_context = page.evaluate(
                    """() => {
                        const list = document.querySelector('.project-manager-list');
                        const rows = document.querySelectorAll('.project-manager-row');
                        const row = rows[rows.length - 1];
                        const trigger = row.querySelector('.project-more-btn');
                        const listRect = list.getBoundingClientRect();
                        const rowRect = row.getBoundingClientRect();
                        const triggerRect = trigger.getBoundingClientRect();
                        return {
                            listRect: { top: listRect.top, bottom: listRect.bottom, left: listRect.left, right: listRect.right },
                            rowRect: { top: rowRect.top, bottom: rowRect.bottom },
                            triggerRect: { top: triggerRect.top, bottom: triggerRect.bottom, left: triggerRect.left, right: triggerRect.right },
                            scrollable: list.scrollHeight > list.clientHeight + 1,
                            scrollTop: list.scrollTop,
                            maxScrollTop: list.scrollHeight - list.clientHeight,
                        };
                    }"""
                )
                assert bottom_context["scrollable"], "test expects a scrollable project list with 8 rows"
                assert abs(bottom_context["scrollTop"] - bottom_context["maxScrollTop"]) <= 2
                assert bottom_context["rowRect"]["bottom"] <= bottom_context["listRect"]["bottom"] + 1.5
                bottom_row.locator(".project-more-btn").click()
                _wait_row_menu_open(page)
                bottom_metrics = page.evaluate(ROW_MENU_METRICS_JS)
                assert bottom_metrics is not None
                rect = bottom_metrics["rect"]
                viewport = bottom_metrics["viewport"]
                assert rect["top"] >= 0 and rect["left"] >= 0, f"bottom menu clipped at top/left: {rect}"
                assert rect["bottom"] <= viewport["height"], f"bottom menu clipped at viewport bottom: {rect} vs {viewport}"
                assert rect["right"] <= viewport["width"], f"bottom menu clipped at viewport right: {rect} vs {viewport}"
                for item in bottom_metrics["items"]:
                    assert item["top"] >= 0 and item["bottom"] <= viewport["height"], f"bottom menu item clipped: {item}"
                    assert item["top"] >= rect["top"] - 0.5 and item["bottom"] <= rect["bottom"] + 0.5, f"item escapes the menu box: {item}"
                hit = page.evaluate(
                    """() => {
                        const menu = document.querySelector('.project-row-menu');
                        const r = menu.getBoundingClientRect();
                        const probes = [
                            [r.left + r.width / 2, r.top + r.height / 2],
                            [r.left + r.width / 2, r.bottom - 4],
                            [r.left + r.width / 2, r.top + 4],
                        ];
                        return probes.every(([x, y]) => {
                            const el = document.elementFromPoint(x, y);
                            return Boolean(el && menu.contains(el));
                        });
                    }"""
                )
                assert hit, "bottom row menu must be the topmost hit-testable layer across its whole height"
                assert bottom_metrics["scrollHeight"] <= bottom_metrics["clientHeight"] + 1
                _shot(page, TILES_DIR / "01b_bottom_row_menu.png", [".project-manager-popover", ".project-row-menu"])
                tiles.append((TILES_DIR / "01b_bottom_row_menu.png", "B: bottom row ... menu stays in viewport"))
                page.keyboard.press("Escape")
                page.wait_for_function("() => !document.querySelector('.project-row-menu')", timeout=3000)

                # Star highlight uses the real .project-star-btn.active selector.
                star_row = page.locator(".project-manager-row").nth(1)
                star_title = star_row.locator(".project-open-button strong").inner_text().strip()
                star = star_row.locator(".project-star-btn")
                color_before = star.evaluate("el => getComputedStyle(el).color")
                star.click()
                # Pinned projects sort to the top, so re-locate the row by its title.
                page.wait_for_function(
                    """(title) => Array.from(document.querySelectorAll('.project-manager-row')).some(row => {
                        const name = (row.querySelector('.project-open-button strong')?.textContent || '').trim();
                        return name === title && Boolean(row.querySelector('.project-star-btn.active'));
                    })""",
                    arg=star_title,
                    timeout=5000,
                )
                pinned_row = page.locator(".project-manager-row", has_text=star_title).first
                # The button color transitions over 120 ms; wait for the settled highlight value.
                page.wait_for_function(
                    """(title) => {
                        const row = Array.from(document.querySelectorAll('.project-manager-row')).find(item => (item.querySelector('.project-open-button strong')?.textContent || '').trim() === title);
                        const btn = row ? row.querySelector('.project-star-btn') : null;
                        return Boolean(btn && btn.classList.contains('active') && getComputedStyle(btn).color === 'rgb(251, 191, 36)');
                    }""",
                    arg=star_title,
                    timeout=3000,
                )
                color_after = pinned_row.locator(".project-star-btn").evaluate("el => getComputedStyle(el).color")
                assert color_before != color_after
                assert color_after == "rgb(251, 191, 36)", f"active star color is {color_after}"
                page.wait_for_timeout(200)
                pinned_row.locator(".project-more-btn").click()
                _wait_row_menu_open(page)
                _shot(page, TILES_DIR / "01c_star_active_row_menu.png", [".project-manager-popover", ".project-row-menu"])
                tiles.append((TILES_DIR / "01c_star_active_row_menu.png", "C: starred row highlight + menu"))
                page.keyboard.press("Escape")
                page.wait_for_function("() => !document.querySelector('.project-row-menu')", timeout=3000)

                # Addendum A: "打开示例工程" must only switch the library to its templates tab.
                projects_before = len(server.projects())
                page.locator("[data-testid='open-studio-demo-button']").click()
                page.wait_for_selector(".template-builtin-row", timeout=5000)
                assert len(server.projects()) == projects_before, "demo button must not create a project"
                assert page.locator(".project-manager-popover").count() == 1, "demo button must keep the library open"
                active_tab_text = page.locator(".project-manager-tab[aria-selected='true']").inner_text().strip()
                assert active_tab_text.startswith("模板"), active_tab_text
                badge = page.locator(".project-manager-tab").nth(1).locator(".project-manager-tab-count").inner_text().strip()
                builtin_rows = page.locator(".template-builtin-row")
                builtin_count = builtin_rows.count()
                assert int(badge) >= 4, f"template tab badge is {badge}"
                assert builtin_count == 4
                builtin_ids = page.evaluate(
                    "() => Array.from(document.querySelectorAll('.template-builtin-row')).map(row => row.getAttribute('data-builtin-template-id'))"
                )
                assert builtin_ids == ["pop-ballad-4x4", "guofeng-pentatonic", "electronic-four-floor", "satb-a-cappella"]
                _shot(page, TILES_DIR / "01d_builtin_templates_via_demo_button.png", [".project-manager-popover"])
                tiles.append((TILES_DIR / "01d_builtin_templates_via_demo_button.png", "D: templates tab after clicking Open Studio Demo"))
                page.wait_for_timeout(150)

                # Escape closes the library itself (row menu is already closed).
                page.keyboard.press("Escape")
                page.wait_for_function("() => !document.querySelector('.project-manager-popover')", timeout=3000)

                _compose_montage(tiles, CLOSEUP_DIR / "01_project_library_menu_and_templates_closeup.png")
                _merge_audit(
                    "fix1_project_library",
                    {
                        "row_open_button_width_before_px": round(width_before, 2),
                        "row_open_button_width_after_px": round(width_after, 2),
                        "row_open_button_width_delta_px": round(abs(width_after - width_before), 3),
                        "menu": {
                            "parent": f"{top_metrics['parentTag']}.{top_metrics['parentClass']}",
                            "rendered_in_place": True,
                            "position": top_metrics["position"],
                            "z_index": top_metrics["zIndex"],
                            "flex_direction": top_metrics["flexDirection"],
                            "background": top_metrics["background"],
                            "box_shadow": top_metrics["boxShadow"],
                            "dom_ancestor_is_scroll_list": top_metrics["domInsideScrollList"],
                            "separator_height_px": top_metrics["separatorHeight"],
                            "rect": top_metrics["rect"],
                        },
                        "menu_items": [
                            {
                                "label": item["label"],
                                "left": round(item["left"], 2),
                                "right": round(item["right"], 2),
                                "top": round(item["top"], 2),
                                "bottom": round(item["bottom"], 2),
                                "width": round(item["right"] - item["left"], 2),
                                "height": round(item["bottom"] - item["top"], 2),
                                "icon_text_gap_px": round(item["iconTextGap"], 2),
                            }
                            for item in items
                        ],
                        "bottom_row": {
                            "list_rect": bottom_context["listRect"],
                            "menu_escapes_list_clip_box": bool(rect["bottom"] > bottom_context["listRect"]["bottom"] - 0.5 or rect["top"] < bottom_context["listRect"]["top"] + 0.5),
                            "row_rect": bottom_context["rowRect"],
                            "trigger_rect": bottom_context["triggerRect"],
                            "menu_rect": bottom_metrics["rect"],
                            "viewport": bottom_metrics["viewport"],
                            "within_viewport": bool(rect["top"] >= 0 and rect["left"] >= 0 and rect["bottom"] <= viewport["height"] and rect["right"] <= viewport["width"]),
                            "clipped": False,
                            "topmost_hit_test": hit,
                        },
                        "star": {
                            "color_before": color_before,
                            "color_after": color_after,
                            "active_class": True,
                        },
                        "escape_closes_row_menu_first": True,
                        "blank_click_closes_row_menu": True,
                        "demo_button_navigation": {
                            "projects_before": projects_before,
                            "projects_after": len(server.projects()),
                            "created_zero": projects_before == len(server.projects()),
                            "popover_open_after_click": True,
                            "active_tab": active_tab_text,
                        },
                        "templates_tab": {
                            "badge": int(badge),
                            "builtin_template_count": builtin_count,
                            "builtin_template_ids": builtin_ids,
                        },
                    },
                )
                expected_errors = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert expected_errors == [], expected_errors
                context.close()
            finally:
                browser.close()


# --------------------------------------------------------------------------
# Addendum A: Open Studio Demo browses templates; welcome card drops the duplicate button
# --------------------------------------------------------------------------

def test_open_studio_demo_button_browses_templates_and_welcome_card_is_clean(tmp_path):
    _require_production_build()
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = _chrome_executable()
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    with StudioServer(tmp_path, 8867) as server:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                # Fresh workspace without the dismissal flag: the first-run welcome card shows.
                context, page, errors = _open_page(browser, server.base, lang="zh-CN", dismiss_welcome=False)
                page.wait_for_selector(".first-run-welcome", timeout=12000)
                page.wait_for_function("() => document.querySelectorAll('.first-run-template-card').length === 4", timeout=CHROME_TIMEOUT_MS)
                card = page.locator(".first-run-welcome")
                text = card.inner_text()
                primary = page.locator(".first-run-primary-actions button")
                primary_texts = [item.strip() for item in primary.all_inner_texts()]
                assert "打开示例工程" not in text, "welcome card must not repeat the demo entry"
                assert "打开示例工程" not in primary_texts, primary_texts
                assert "从空白工程开始" in primary_texts, primary_texts
                assert len(primary_texts) == 1, primary_texts  # Flash Score is hidden in fixture mode
                cards = page.locator(".first-run-template-card")
                assert cards.count() == 4
                assert all(cards.nth(i).is_enabled() for i in range(4))
                assert primary.first.is_enabled()

                TILES_DIR.mkdir(parents=True, exist_ok=True)
                card.screenshot(path=str(TILES_DIR / "04a_welcome_card.png"))
                # Full 1440x900 first-open screen for a brand-new user: welcome card still open.
                CLOSEUP_DIR.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(CLOSEUP_DIR / "06_first_run_welcome_fullscreen_1440x900.png"))

                # The 4 starter cards are clickable: pick the 4th (SATB) and verify pure zh names.
                cards.nth(3).click()
                assert _wait_until(lambda: page.locator(".title-input").input_value() == "四部清唱和声"), page.locator(".title-input").input_value()
                assert page.locator(".first-run-welcome").count() == 0
                satb_id = page.locator(".project-select").evaluate("el => el.value")
                satb = server.project(satb_id)
                satb_tracks = [track["name"] for track in satb["tracks"]]
                assert satb_tracks == ["高音声部", "中音声部", "次中音声部", "低音声部"], satb_tracks

                # The library entry now behaves as a templates tab shortcut only.
                projects_before = len(server.projects())
                _open_manager(page)
                demo = page.locator("[data-testid='open-studio-demo-button']")
                tooltip_zh = demo.get_attribute("title") or ""
                assert tooltip_zh == "浏览并选用内置多轨示例模板", tooltip_zh
                demo.click()
                page.wait_for_selector(".template-builtin-row", timeout=5000)
                assert len(server.projects()) == projects_before, "clicking Open Studio Demo must not create a project"
                assert page.locator(".project-manager-popover").count() == 1, "clicking Open Studio Demo must keep the library open"
                active_tab = page.locator(".project-manager-tab[aria-selected='true']").inner_text().strip()
                assert active_tab.startswith("模板"), active_tab
                rows = page.locator(".template-builtin-row")
                assert rows.count() == 4
                assert all(rows.nth(i).is_enabled() for i in range(4))
                builtin_ids = page.evaluate("() => Array.from(document.querySelectorAll('.template-builtin-row')).map(row => row.getAttribute('data-builtin-template-id'))")
                assert builtin_ids == ["pop-ballad-4x4", "guofeng-pentatonic", "electronic-four-floor", "satb-a-cappella"]

                # Clicking again while already on the templates tab stays put without errors or creations.
                demo.click()
                page.wait_for_timeout(200)
                assert len(server.projects()) == projects_before
                assert page.locator(".project-manager-popover").count() == 1
                assert page.locator(".project-manager-tab[aria-selected='true']").inner_text().strip().startswith("模板")

                # 4 choices are actually usable: pick guofeng from the templates list.
                page.locator(".template-builtin-row[data-builtin-template-id='guofeng-pentatonic'] .template-instantiate-button").click()
                assert _wait_until(lambda: page.locator(".title-input").input_value() == "国风五声编配"), page.locator(".title-input").input_value()
                assert len(server.projects()) == projects_before + 1

                _merge_audit(
                    "fixA_demo_entry",
                    {
                        "welcome_card": {
                            "primary_buttons": primary_texts,
                            "demo_button_present": False,
                            "template_card_count": 4,
                            "template_cards_enabled": True,
                            "clicked_card_title": "四部清唱和声",
                            "clicked_card_track_names": satb_tracks,
                        },
                        "demo_button": {
                            "tooltip_zh": tooltip_zh,
                            "projects_before": projects_before,
                            "projects_after_click": projects_before,
                            "created_zero": True,
                            "popover_open_after_click": True,
                            "active_tab": active_tab,
                            "builtin_rows": 4,
                            "builtin_ids": builtin_ids,
                            "reclick_stays_on_templates": True,
                            "after_use_title": "国风五声编配",
                            "after_use_project_count": len(server.projects()),
                        },
                    },
                )
                expected_errors = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert expected_errors == [], expected_errors
                context.close()
            finally:
                browser.close()


# --------------------------------------------------------------------------
# Addendum B: blank-project guard, cooldown, auto-numbered titles, toasts
# --------------------------------------------------------------------------

DELAY_PROJECT_POSTS_SCRIPT = r"""
(() => {
  const originalFetch = window.fetch.bind(window);
  window.__bdfDelayProjectPosts = true;
  window.fetch = async (input, init) => {
    try {
      const url = typeof input === 'string' ? input : (input && input.url) || '';
      const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      if (window.__bdfDelayProjectPosts && method === 'POST' && /\/api\/projects(\/builtin-templates\/[^/?#]+|\/studio-demo)?$/.test(url.split('?')[0])) {
        await new Promise(resolve => setTimeout(resolve, 450));
      }
    } catch (error) {}
    return originalFetch(input, init);
  };
})();
"""


def test_blank_project_no_repeat_toast_and_numbered_creation(tmp_path):
    _require_production_build()
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = _chrome_executable()
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    with StudioServer(tmp_path, 8868) as server:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                context, page, errors = _open_page(browser, server.base, init_scripts=[DELAY_PROJECT_POSTS_SCRIPT])
                assert page.locator(".title-input").input_value() == "未命名 BDF Studio 工程"
                assert len(server.projects()) == 1
                audit: dict = {}

                def busy_visible() -> bool:
                    return page.locator("[data-testid='project-transition-busy']").count() > 0

                # 1) Blank default project: 3 rapid clicks on the top-bar + must not create anything.
                blank_burst = page.evaluate(
                    """() => new Promise(resolve => {
                        const start = performance.now();
                        const stamps = [];
                        let fired = 0;
                        const fire = (delay) => setTimeout(() => {
                            const button = document.querySelector('.new-project');
                            stamps.push({ at: Math.round(performance.now() - start), disabled: button ? button.disabled : null });
                            if (button) button.click();
                            fired += 1;
                            if (fired === 3) {
                                setTimeout(() => resolve({
                                    clicks: fired,
                                    stamps,
                                    toast: (document.querySelector('[data-testid="project-notice-toast"]')?.textContent || '').trim(),
                                    error_banners: document.querySelectorAll('.error-banner').length,
                                    busy: Boolean(document.querySelector('[data-testid="project-transition-busy"]')),
                                }), 80);
                            }
                        }, delay);
                        fire(0); fire(45); fire(90);
                    })"""
                )
                assert blank_burst["clicks"] == 3
                assert blank_burst["stamps"][-1]["at"] - blank_burst["stamps"][0]["at"] <= 150, blank_burst
                assert blank_burst["toast"] == "当前已是空白工程", blank_burst
                assert blank_burst["error_banners"] == 0
                assert blank_burst["busy"] is False
                assert len(server.projects()) == 1, "blank project + clicks must not create projects"
                assert page.locator(".title-input").input_value() == "未命名 BDF Studio 工程"
                audit["blank_default_triple_click"] = {
                    "clicks": blank_burst["clicks"],
                    "span_ms": blank_burst["stamps"][-1]["at"] - blank_burst["stamps"][0]["at"],
                    "projects_before": 1,
                    "projects_after": len(server.projects()),
                    "toast": blank_burst["toast"],
                    "error_banners": blank_burst["error_banners"],
                    "busy": blank_burst["busy"],
                }

                # The library "+ 新建工程" button on a blank project behaves the same and keeps the popover open.
                _open_manager(page)
                page.locator(".project-manager-new-btn").click()
                page.wait_for_function(
                    """() => (document.querySelector('[data-testid="project-notice-toast"]')?.textContent || '').trim() === '当前已是空白工程'""",
                    timeout=3000,
                )
                page.wait_for_timeout(150)
                assert page.locator(".project-manager-popover").count() == 1
                assert len(server.projects()) == 1
                audit["library_new_on_blank"] = {
                    "projects_after": len(server.projects()),
                    "toast": "当前已是空白工程",
                    "popover_stayed_open": True,
                }
                _close_manager(page)

                # 2) Switch to a content project (国风五声编配) then hammer + three times inside 150 ms.
                _open_template_via_library(page, "guofeng-pentatonic", "国风五声编配")
                assert len(server.projects()) == 2
                assert sorted(item["title"] for item in server.projects()) == sorted(["未命名 BDF Studio 工程", "国风五声编配"])
                burst = page.evaluate(
                    """() => new Promise(resolve => {
                        const start = performance.now();
                        const stamps = [];
                        let fired = 0;
                        const fire = (delay) => setTimeout(() => {
                            const button = document.querySelector('.new-project');
                            stamps.push({
                                at: Math.round(performance.now() - start),
                                disabled: button ? button.disabled : null,
                                busy: Boolean(document.querySelector('[data-testid="project-transition-busy"]')),
                            });
                            if (button) button.click();
                            fired += 1;
                            if (fired === 3) resolve({ clicks: fired, stamps });
                        }, delay);
                        fire(0); fire(45); fire(90);
                    })"""
                )
                assert burst["clicks"] == 3 and burst["stamps"][-1]["at"] - burst["stamps"][0]["at"] <= 150
                assert burst["stamps"][0]["disabled"] is False
                assert burst["stamps"][1]["disabled"] is True and burst["stamps"][2]["disabled"] is True, burst
                assert _wait_until(
                    lambda: len(server.projects()) == 3 and page.locator(".title-input").input_value() == "未命名 BDF Studio 工程 2",
                    timeout=12,
                ), (len(server.projects()), page.locator(".title-input").input_value())
                page.wait_for_function(
                    """() => (document.querySelector('[data-testid="project-notice-toast"]')?.textContent || '').trim() === '已新建工程：未命名 BDF Studio 工程 2'""",
                    timeout=5000,
                )
                new_id = page.locator(".project-select").evaluate("el => el.value")
                assert _wait_until(lambda: not busy_visible(), timeout=3.0)
                assert sorted(item["title"] for item in server.projects()) == sorted(["未命名 BDF Studio 工程", "未命名 BDF Studio 工程 2", "国风五声编配"])
                audit["burst_after_content"] = {
                    "clicks": burst["clicks"],
                    "span_ms": burst["stamps"][-1]["at"] - burst["stamps"][0]["at"],
                    "disabled_flags": [stamp["disabled"] for stamp in burst["stamps"]],
                    "projects_before": 2,
                    "projects_after": len(server.projects()),
                    "orphans": len(server.projects()) - 3,
                    "new_title": "未命名 BDF Studio 工程 2",
                    "new_project_id": new_id,
                    "toast": "已新建工程：未命名 BDF Studio 工程 2",
                }

                # 3) A click right after completion (inside the 400 ms create cooldown) adds nothing.
                count_before_immediate = len(server.projects())
                page.evaluate("() => { const button = document.querySelector('.new-project'); if (button) button.click(); }")
                page.wait_for_timeout(250)
                assert len(server.projects()) == count_before_immediate, "click inside the create cooldown created a project"
                assert busy_visible() is False

                # 4) After the cooldown, the same click is answered by the blank-project guard because
                #    the newly active project is a numbered blank one.
                page.wait_for_timeout(500)
                page.evaluate("() => { const button = document.querySelector('.new-project'); if (button) button.click(); }")
                page.wait_for_function(
                    """() => (document.querySelector('[data-testid="project-notice-toast"]')?.textContent || '').trim() === '当前已是空白工程'""",
                    timeout=4000,
                )
                assert len(server.projects()) == count_before_immediate
                assert page.locator(".title-input").input_value() == "未命名 BDF Studio 工程 2"
                audit["numbered_blank_recognized"] = {
                    "toast": "当前已是空白工程",
                    "projects_after": len(server.projects()),
                    "active_title": page.locator(".title-input").input_value(),
                }

                CLOSEUP_DIR.mkdir(parents=True, exist_ok=True)
                toast_clip = _shot(page, TILES_DIR / "04b_blank_toast.png", [".transport-left", "[data-testid='project-notice-toast']"])
                audit["toast_clip_rect"] = toast_clip

                welcome_tile = TILES_DIR / "04a_welcome_card.png"
                if welcome_tile.exists():
                    _stack_images(
                        [
                            (welcome_tile, "A: first-run welcome card without the duplicate Open Studio Demo button (4 starter templates)"),
                            (TILES_DIR / "04b_blank_toast.png", "B: blank project + click shows the light toast (Already on a blank project)"),
                        ],
                        CLOSEUP_DIR / "04_welcome_card_and_blank_toast_closeup.png",
                    )
                    audit["closeup_04_composed"] = True
                else:
                    audit["closeup_04_composed"] = False  # standalone run only; the full gate composes it
                _merge_audit("fixB_blank_and_numbered", audit)

                expected_errors = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert expected_errors == [], expected_errors
                context.close()
            finally:
                browser.close()


# --------------------------------------------------------------------------
# Fix 2 / Addendum B: single-flight transitions, blank guard, numbering, failure path
# --------------------------------------------------------------------------

def test_project_transitions_are_single_flight_without_orphans_or_jump_back(tmp_path):
    _require_production_build()
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = _chrome_executable()
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    with StudioServer(tmp_path, 8864) as server:
        alpha = server.create_project("工程甲")
        beta = server.create_project("工程乙")
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                context, page, errors = _open_page(browser, server.base, init_scripts=[DELAY_PROJECT_POSTS_SCRIPT])

                def current_project_id() -> str:
                    return page.locator(".project-select").evaluate("el => el.value")

                def title() -> str:
                    return page.locator(".title-input").input_value()

                def project_count() -> int:
                    return len(server.projects())

                def highlighted_id() -> str:
                    return page.locator(".project-manager-row.current").first.get_attribute("data-project-id") or ""

                def highlighted_title() -> str:
                    return page.locator(".project-manager-row.current .project-open-button strong").inner_text().strip()

                def project_by_id(project_id: str) -> dict:
                    for item in server.projects():
                        if item["id"] == project_id:
                            return item
                    raise AssertionError(f"project {project_id} missing on the server")

                def busy_visible() -> bool:
                    return page.locator("[data-testid='project-transition-busy']").count() > 0

                def observe_jumps(expected_id: str, duration_ms: int = 1500) -> dict:
                    """Poll the live project id for 1.5 s and count any sample that is not the expected id."""
                    return page.evaluate(
                        """(args) => new Promise(resolve => {
                            const [expected, duration] = args;
                            const samples = [];
                            const start = performance.now();
                            const read = () => (document.querySelector('.project-select')?.value || '');
                            const timer = setInterval(() => {
                                samples.push(read());
                                if (performance.now() - start >= duration) {
                                    clearInterval(timer);
                                    const foreign = samples.filter(id => id !== expected);
                                    resolve({ sample_count: samples.length, jumps: foreign.length, distinct_ids: Array.from(new Set(samples)) });
                                }
                            }, 100);
                        })""",
                        [expected_id, duration_ms],
                    )

                audit: dict = {}
                initial_id = current_project_id()
                assert initial_id in {alpha["id"], beta["id"]}

                # A) Rapid double click on the top-bar + while the first create is in flight.
                before = project_count()
                flight = page.evaluate(
                    """() => new Promise(resolve => {
                        const plus = document.querySelector('.new-project');
                        plus.click();
                        setTimeout(() => {
                            const again = document.querySelector('.new-project');
                            const snapshot = {
                                disabled: again ? again.disabled : null,
                                ariaBusy: again ? again.getAttribute('aria-busy') : null,
                                busyIndicator: Boolean(document.querySelector('[data-testid="project-transition-busy"]')),
                            };
                            if (again) again.click();
                            resolve(snapshot);
                        }, 70);
                    })"""
                )
                assert flight["disabled"] is True, "top-bar + must be disabled while a transition is in flight"
                assert flight["ariaBusy"] == "true"
                assert flight["busyIndicator"] is True, "visible in-progress indicator is required during transitions"
                assert _wait_until(lambda: project_count() == before + 1), "first create never landed"
                assert _wait_until(lambda: title() == "未命名 BDF Studio 工程" and current_project_id() != initial_id)
                blank_id = current_project_id()
                page.wait_for_function(
                    """() => (document.querySelector('[data-testid="project-notice-toast"]')?.textContent || '').trim() === '已新建工程：未命名 BDF Studio 工程'""",
                    timeout=4000,
                )
                assert _wait_until(lambda: not busy_visible(), timeout=3.0), "busy indicator never cleared"
                jumps = observe_jumps(blank_id, 1500)
                assert jumps["jumps"] == 0, f"project jumped away after create: {jumps}"
                assert project_count() == before + 1, "double click created orphan projects"
                assert title() == "未命名 BDF Studio 工程"
                _open_manager(page)
                assert highlighted_id() == blank_id == current_project_id()
                assert highlighted_title() == title() == project_by_id(blank_id)["title"]
                audit["rapid_double_click_top_plus"] = {
                    "projects_before": before,
                    "projects_after": project_count(),
                    "orphans": project_count() - (before + 1),
                    "second_click_button_disabled": flight["disabled"],
                    "aria_busy": flight["ariaBusy"],
                    "busy_indicator_visible": flight["busyIndicator"],
                    "title": title(),
                    "project_id": blank_id,
                    "highlighted_row_id": highlighted_id(),
                    "created_toast": "已新建工程：未命名 BDF Studio 工程",
                    "title_project_id_highlight_consistent": highlighted_id() == blank_id == current_project_id() == project_by_id(blank_id)["id"],
                    "jump_samples_1500ms": jumps,
                }
                _close_manager(page)

                # B) Switch to a non-blank project, then rapid double click on the library "+ 新建工程" itself.
                _open_projects_tab(page)
                page.locator(".project-manager-row", has_text="工程乙").first.locator(".project-open-button").click()
                assert _wait_until(lambda: title() == "工程乙" and current_project_id() == beta["id"])
                before = project_count()
                _open_manager(page)
                library_flight = page.evaluate(
                    """(alphaId) => new Promise(resolve => {
                        const button = document.querySelector('.project-manager-new-btn');
                        const snapshot = { captured: Boolean(button) };
                        button.click();
                        setTimeout(() => {
                            snapshot.second_click_target_connected = button.isConnected;
                            snapshot.second_click_target_disabled = button.disabled;
                            // Second rapid click while the create request is in flight: the button stays
                            // mounted (the library only closes after a successful create) but is disabled.
                            button.click();
                            setTimeout(() => {
                                const current = document.querySelector('.project-manager-new-btn');
                                const rows = Array.from(document.querySelectorAll('.project-manager-row .project-open-button'));
                                snapshot.popover_open_during_flight = Boolean(document.querySelector('.project-manager-popover'));
                                snapshot.reopened_new_disabled = current ? current.disabled : null;
                                snapshot.reopened_row_disabled = rows.map(row => row.disabled);
                                snapshot.busy_indicator = Boolean(document.querySelector('[data-testid="project-transition-busy"]'));
                                if (current) current.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
                                // The project dropdown stays operable on purpose: try to switch to an existing
                                // project through it while the create is still in flight.
                                const select = document.querySelector('.project-select');
                                snapshot.select_present = Boolean(select);
                                snapshot.select_disabled = select ? select.disabled : null;
                                snapshot.select_value_before = select ? select.value : null;
                                if (select) {
                                    select.value = alphaId;
                                    select.dispatchEvent(new Event('input', { bubbles: true }));
                                    select.dispatchEvent(new Event('change', { bubbles: true }));
                                }
                                snapshot.select_tried = Boolean(select);
                                resolve(snapshot);
                            }, 90);
                        }, 60);
                    })""",
                    alpha["id"],
                )
                assert library_flight["captured"] is True
                assert library_flight["second_click_target_connected"] is True, "the library stays open until the create resolves"
                assert library_flight["second_click_target_disabled"] is True, "the library new button must be disabled while creating"
                assert library_flight["popover_open_during_flight"] is True
                assert library_flight["reopened_new_disabled"] is True
                assert library_flight["reopened_row_disabled"] and all(library_flight["reopened_row_disabled"])
                assert library_flight["busy_indicator"] is True
                assert library_flight["select_present"] is True and library_flight["select_disabled"] is False, "the project dropdown must stay operable while busy"
                assert _wait_until(lambda: project_count() == before + 1), "library create double click created orphan projects"
                assert _wait_until(lambda: title() == "未命名 BDF Studio 工程 2" and current_project_id() != beta["id"]), (
                    title(),
                    page.locator(".project-select").evaluate("el => el.value"),
                )
                library_blank_id = current_project_id()
                page.wait_for_function(
                    """() => (document.querySelector('[data-testid="project-notice-toast"]')?.textContent || '').trim() === '已新建工程：未命名 BDF Studio 工程 2'""",
                    timeout=4000,
                )
                assert _wait_until(lambda: not busy_visible(), timeout=3.0)
                jumps = observe_jumps(library_blank_id, 1500)
                assert jumps["jumps"] == 0, f"project jumped away after library create: {jumps}"
                assert project_count() == before + 1, "library double click leaked orphan projects"
                assert title() == "未命名 BDF Studio 工程 2" and current_project_id() == library_blank_id
                assert current_project_id() != alpha["id"], "the single-flight lock must reject a dropdown switch while creating"
                _open_projects_tab(page)
                assert highlighted_id() == library_blank_id == current_project_id()
                assert highlighted_title() == title() == project_by_id(library_blank_id)["title"]
                audit["rapid_double_click_library_new"] = {
                    "projects_before": before,
                    "projects_after": project_count(),
                    "orphans": project_count() - (before + 1),
                    "second_click_target_connected": library_flight["second_click_target_connected"],
                    "second_click_target_disabled": library_flight["second_click_target_disabled"],
                    "popover_open_during_flight": library_flight["popover_open_during_flight"],
                    "reopened_buttons_disabled": {
                        "new": library_flight["reopened_new_disabled"],
                        "rows": library_flight["reopened_row_disabled"],
                    },
                    "busy_indicator_visible": library_flight["busy_indicator"],
                    "project_dropdown_switch_attempt": {
                        "select_enabled_during_flight": not library_flight["select_disabled"],
                        "attempted_project_id": alpha["id"],
                        "final_project_id": library_blank_id,
                        "rejected_by_lock": library_blank_id != alpha["id"],
                    },
                    "title": title(),
                    "project_id": library_blank_id,
                    "highlighted_row_id": highlighted_id(),
                    "jump_samples_1500ms": jumps,
                }
                _close_manager(page)

                # C) Use the template library (via Open Studio Demo) to switch to 国风五声编配.
                before = project_count()
                _open_template_via_library(page, "guofeng-pentatonic", "国风五声编配")
                template_id = current_project_id()
                template_project = server.project(template_id)
                assert template_project["metadata"]["key_signature"] == {"root": 9, "scale": "minor_pentatonic"}
                assert template_project["metadata"]["builtin_template_id"] == "guofeng-pentatonic"
                assert [track["name"] for track in template_project["tracks"]] == ["人声引导", "笛声旋律", "低音弦"]
                assert template_project["chord_track"]["clips"]
                assert project_count() == before + 1
                audit["open_template_via_library"] = {
                    "projects_before": before,
                    "projects_after": project_count(),
                    "template_title": title(),
                    "template_project_id": template_id,
                    "template_track_names": [track["name"] for track in template_project["tracks"]],
                    "template_click_does_not_create_orphan": True,
                }

                # D) Hammer the top-bar + three times inside 150 ms from the non-blank template project.
                before = project_count()
                burst = page.evaluate(
                    """() => new Promise(resolve => {
                        const start = performance.now();
                        const stamps = [];
                        let fired = 0;
                        const fire = (delay) => setTimeout(() => {
                            const button = document.querySelector('.new-project');
                            stamps.push({
                                at: Math.round(performance.now() - start),
                                disabled: button ? button.disabled : null,
                                busy: Boolean(document.querySelector('[data-testid="project-transition-busy"]')),
                            });
                            if (button) button.click();
                            fired += 1;
                            if (fired === 3) resolve({ clicks: fired, stamps });
                        }, delay);
                        fire(0); fire(45); fire(90);
                    })"""
                )
                assert burst["clicks"] == 3 and burst["stamps"][-1]["at"] - burst["stamps"][0]["at"] <= 150
                assert burst["stamps"][0]["disabled"] is False
                assert burst["stamps"][1]["disabled"] is True and burst["stamps"][2]["disabled"] is True, burst
                assert _wait_until(lambda: project_count() == before + 1 and title() == "未命名 BDF Studio 工程 3", timeout=12), (project_count(), title())
                blank3_id = current_project_id()
                page.wait_for_function(
                    """() => (document.querySelector('[data-testid="project-notice-toast"]')?.textContent || '').trim() === '已新建工程：未命名 BDF Studio 工程 3'""",
                    timeout=5000,
                )
                assert _wait_until(lambda: not busy_visible(), timeout=3.0)
                assert project_count() == before + 1, "triple click burst leaked orphan projects"
                # Immediately alternate back to the template project and confirm nothing is cross-wired.
                _open_projects_tab(page)
                page.locator(".project-manager-row", has_text="国风五声编配").first.locator(".project-open-button").click()
                assert _wait_until(lambda: title() == "国风五声编配" and current_project_id() == template_id)
                jumps = observe_jumps(template_id, 1500)
                assert jumps["jumps"] == 0, f"project jumped back after alternating switches: {jumps}"
                assert title() == "国风五声编配" and current_project_id() == template_id
                assert server.project(blank3_id)["title"] == "未命名 BDF Studio 工程 3", "new blank project title was overwritten"
                assert [track["name"] for track in server.project(template_id)["tracks"]] == ["人声引导", "笛声旋律", "低音弦"]
                assert project_count() == before + 1
                _open_projects_tab(page)
                assert highlighted_id() == template_id
                assert highlighted_title() == "国风五声编配"
                _close_manager(page)
                audit["burst_triple_click_top_plus"] = {
                    "clicks": burst["clicks"],
                    "span_ms": burst["stamps"][-1]["at"] - burst["stamps"][0]["at"],
                    "disabled_flags": [stamp["disabled"] for stamp in burst["stamps"]],
                    "projects_before": before,
                    "projects_after": project_count(),
                    "orphans": project_count() - (before + 1),
                    "new_title": "未命名 BDF Studio 工程 3",
                    "new_project_id": blank3_id,
                    "created_toast": "已新建工程：未命名 BDF Studio 工程 3",
                    "alternate_back_project_id": template_id,
                    "jump_samples_1500ms": jumps,
                }

                # E) Rename the current project and switch away INSIDE the 220 ms save-debounce window:
                #    the pending save must be flushed to the OLD project, never applied to the new one.
                _close_manager(page)
                debounce_edit = page.evaluate(
                    """(targetTitle) => new Promise(resolve => {
                        const input = document.querySelector('.title-input');
                        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                        const editAt = performance.now();
                        setter.call(input, '国风五声编配 改');
                        input.dispatchEvent(new Event('input', { bubbles: true }));
                        document.querySelector('.project-action').click();
                        const clickRow = (attempt) => {
                            if (!document.querySelector('.project-manager-row')) {
                                const projectsTab = document.querySelectorAll('.project-manager-tab')[0];
                                if (projectsTab) projectsTab.click();
                            }
                            const row = Array.from(document.querySelectorAll('.project-manager-row')).find(item => (item.querySelector('.project-open-button strong')?.textContent || '').trim() === targetTitle);
                            if (!row && attempt < 3) {
                                setTimeout(() => clickRow(attempt + 1), 0);
                                return;
                            }
                            const button = row ? row.querySelector('.project-open-button') : null;
                            const clickAt = performance.now();
                            if (button) button.click();
                            resolve({ edit_at: editAt, click_at: clickAt, gap_ms: clickAt - editAt, row_found: Boolean(button) });
                        };
                        clickRow(0);
                    })""",
                    "工程甲",
                )
                assert debounce_edit["row_found"] is True, "project row did not render before the debounce elapsed"
                assert debounce_edit["gap_ms"] < 220.0, f"switch was not issued inside the 220 ms debounce window: {debounce_edit}"
                assert _wait_until(lambda: title() == "工程甲" and current_project_id() == alpha["id"])
                jumps = observe_jumps(alpha["id"], 1500)
                assert jumps["jumps"] == 0, f"project jumped back after switching: {jumps}"
                assert title() == "工程甲" and current_project_id() == alpha["id"]
                assert server.project(template_id)["title"] == "国风五声编配 改", "debounced rename of the previous project was lost"
                assert [track["name"] for track in server.project(template_id)["tracks"]] == ["人声引导", "笛声旋律", "低音弦"]
                assert server.project(alpha["id"])["title"] == "工程甲", "stale save overwrote the newly active project"
                _open_projects_tab(page)
                assert highlighted_id() == alpha["id"] == current_project_id()
                assert highlighted_title() == "工程甲"
                audit["rename_and_switch_back"] = {
                    "edited_title": "国风五声编配 改",
                    "edit_to_switch_gap_ms": round(debounce_edit["gap_ms"], 2),
                    "inside_220ms_debounce_window": bool(debounce_edit["gap_ms"] < 220.0),
                    "old_project_persisted_title": server.project(template_id)["title"],
                    "new_active_project_title": server.project(alpha["id"])["title"],
                    "project_id": current_project_id(),
                    "expected_project_id": alpha["id"],
                    "highlighted_row_id": highlighted_id(),
                    "highlighted_row_title": highlighted_title(),
                    "jump_samples_1500ms": jumps,
                }
                _close_manager(page)

                # F) Failure path: the library closes immediately, so an async create failure must surface clearly
                #    and release the single-flight lock again.
                page.evaluate(
                    """() => {
                        const original = window.fetch.bind(window);
                        window.__bdfOriginalFetch = original;
                        window.fetch = (input, init) => {
                            const url = typeof input === 'string' ? input : (input && input.url) || '';
                            const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
                            if (method === 'POST' && /\\/api\\/projects$/.test(url.split('?')[0])) {
                                return Promise.reject(new Error('simulated project create failure'));
                            }
                            return original(input, init);
                        };
                    }"""
                )
                before_failure = project_count()
                _open_manager(page)
                page.locator(".project-manager-new-btn").click()
                page.wait_for_selector(".error-banner.global", timeout=CHROME_TIMEOUT_MS)
                banner_text = page.locator(".error-banner.global").inner_text().strip()
                assert "simulated project create failure" in banner_text, banner_text
                assert project_count() == before_failure, "failed create must not add a project"
                assert _wait_until(lambda: not busy_visible(), timeout=3.0), "lock was not released after the failure"
                assert page.locator(".new-project").is_enabled()
                audit["library_create_failure_surfaces_error"] = {
                    "banner_text": banner_text,
                    "projects_before": before_failure,
                    "projects_after": project_count(),
                    "busy_released": True,
                    "top_plus_reenabled": True,
                }
                page.evaluate("() => { if (window.__bdfOriginalFetch) window.fetch = window.__bdfOriginalFetch; }")
                _close_manager(page)
                page.locator(".error-banner.global").click()
                page.wait_for_function("() => !document.querySelector('.error-banner.global')", timeout=3000)

                audit["title_project_id_highlight_consistent"] = True
                _merge_audit("fix2_transitions", audit)

                expected_errors = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert expected_errors == [], expected_errors
                context.close()
            finally:
                browser.close()


# --------------------------------------------------------------------------
# Addendum B.3: alternating template switches never cross-wire project content
# --------------------------------------------------------------------------

def test_alternating_template_switches_preserve_project_content(tmp_path):
    _require_production_build()
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = _chrome_executable()
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    with StudioServer(tmp_path, 8869) as server:
        demo_b = server.create_studio_demo()
        demo_id = demo_b["id"]
        demo_title = demo_b["title"]
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                context, page, errors = _open_page(browser, server.base, lang="zh-CN")

                def current_project_id() -> str:
                    return page.locator(".project-select").evaluate("el => el.value")

                def title() -> str:
                    return page.locator(".title-input").input_value()

                def observe_jumps(expected_id: str, duration_ms: int = 1500) -> dict:
                    return page.evaluate(
                        """(args) => new Promise(resolve => {
                            const [expected, duration] = args;
                            const samples = [];
                            const start = performance.now();
                            const read = () => (document.querySelector('.project-select')?.value || '');
                            const timer = setInterval(() => {
                                samples.push(read());
                                if (performance.now() - start >= duration) {
                                    clearInterval(timer);
                                    const foreign = samples.filter(id => id !== expected);
                                    resolve({ sample_count: samples.length, jumps: foreign.length, distinct_ids: Array.from(new Set(samples)) });
                                }
                            }, 100);
                        })""",
                        [expected_id, duration_ms],
                    )

                assert title() == demo_title and current_project_id() == demo_id, "boot should open the seeded studio-demo project"

                # A: open the 国风五声编配 template from the library (via Open Studio Demo -> templates -> Use).
                _open_template_via_library(page, "guofeng-pentatonic", "国风五声编配")
                a_id = current_project_id()
                a_snapshot = server.project(a_id)
                a_tracks = [track["name"] for track in a_snapshot["tracks"]]
                a_note_count = sum(len(track.get("notes", [])) for track in a_snapshot["tracks"])
                a_chord_clips = len(a_snapshot["chord_track"]["clips"])
                assert a_tracks == ["人声引导", "笛声旋律", "低音弦"]

                # B: immediately switch to the multi-track studio-demo project.
                _open_projects_tab(page)
                page.locator(".project-manager-row", has_text=demo_title).first.locator(".project-open-button").click()
                assert _wait_until(lambda: current_project_id() == demo_id and title() == demo_title)

                # C: create a fresh project C and rename it.
                page.evaluate("() => { const button = document.querySelector('.new-project'); if (button) button.click(); }")
                assert _wait_until(lambda: title() == "未命名 BDF Studio 工程" and current_project_id() != demo_id)
                c_id = current_project_id()

                # D: edit C's title and immediately switch back to A inside the save-debounce window.
                switch = page.evaluate(
                    """(targetTitle) => new Promise(resolve => {
                        const input = document.querySelector('.title-input');
                        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                        const editAt = performance.now();
                        setter.call(input, '临时工程 C 改名');
                        input.dispatchEvent(new Event('input', { bubbles: true }));
                        document.querySelector('.project-action').click();
                        const clickRow = (attempt) => {
                            if (!document.querySelector('.project-manager-row')) {
                                const projectsTab = document.querySelectorAll('.project-manager-tab')[0];
                                if (projectsTab) projectsTab.click();
                            }
                            const row = Array.from(document.querySelectorAll('.project-manager-row')).find(item => (item.querySelector('.project-open-button strong')?.textContent || '').trim() === targetTitle);
                            if (!row && attempt < 3) {
                                setTimeout(() => clickRow(attempt + 1), 0);
                                return;
                            }
                            const button = row ? row.querySelector('.project-open-button') : null;
                            const clickAt = performance.now();
                            if (button) button.click();
                            resolve({ gap_ms: clickAt - editAt, row_found: Boolean(button) });
                        };
                        clickRow(0);
                    })""",
                    "国风五声编配",
                )
                assert switch["row_found"] is True
                assert switch["gap_ms"] < 220.0, f"switch was not issued inside the 220 ms debounce window: {switch}"
                assert _wait_until(lambda: title() == "国风五声编配" and current_project_id() == a_id)
                jumps = observe_jumps(a_id, 1500)
                assert jumps["jumps"] == 0, f"project jumped while alternating: {jumps}"
                assert title() == "国风五声编配" and current_project_id() == a_id

                final_a = server.project(a_id)
                final_b = server.project(demo_id)
                final_c = server.project(c_id)
                assert final_a["title"] == "国风五声编配"
                assert [track["name"] for track in final_a["tracks"]] == a_tracks
                assert sum(len(track.get("notes", [])) for track in final_a["tracks"]) == a_note_count, "template A notes changed after alternating switches"
                assert len(final_a["chord_track"]["clips"]) == a_chord_clips
                assert final_b["title"] == demo_title, "studio-demo title was overwritten"
                assert final_c["title"] == "临时工程 C 改名", "rename of C was lost during the fast switch"
                assert len(server.projects()) == 3
                _open_projects_tab(page)
                assert page.locator(".project-manager-row.current").first.get_attribute("data-project-id") == a_id
                assert page.locator(".project-manager-row.current .project-open-button strong").inner_text().strip() == "国风五声编配"
                _merge_audit(
                    "fixB_alternating_switches",
                    {
                        "sequence": ["studio-demo (B boot)", "guofeng template (A)", "studio-demo (B)", "+ new project (C)", "rename C", "switch back to A"],
                        "template_a": {"id": a_id, "title": "国风五声编配", "tracks": a_tracks, "note_count": a_note_count, "chord_clips": a_chord_clips},
                        "studio_demo_b": {"id": demo_id, "title": final_b["title"]},
                        "project_c": {"id": c_id, "title": final_c["title"], "edit_to_switch_gap_ms": round(switch["gap_ms"], 2)},
                        "final_active": {"id": current_project_id(), "title": title()},
                        "project_count": len(server.projects()),
                        "jump_samples_1500ms": jumps,
                        "content_intact": True,
                    },
                )
                expected_errors = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert expected_errors == [], expected_errors
                context.close()
            finally:
                browser.close()


# --------------------------------------------------------------------------
# Fix 3 / Addendum C: template library and pure-locale track + clip names
# --------------------------------------------------------------------------

def test_builtin_templates_use_pure_locale_track_and_clip_names(tmp_path):
    _require_production_build()
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = _chrome_executable()
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    with StudioServer(tmp_path, 8865) as server:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            audit: dict = {}
            try:
                # --- zh-CN ---
                context, page, errors = _open_page(browser, server.base, lang="zh-CN")
                _open_manager(page)
                demo = page.locator("[data-testid='open-studio-demo-button']")
                tooltip_zh = demo.get_attribute("title") or ""
                assert tooltip_zh == "浏览并选用内置多轨示例模板", tooltip_zh
                demo.click()
                page.wait_for_selector(".template-builtin-row", timeout=5000)
                zh_names = page.evaluate("() => Array.from(document.querySelectorAll('.template-builtin-row strong')).map(el => el.textContent.trim())")
                zh_badge = page.locator(".project-manager-tab").nth(1).locator(".project-manager-tab-count").inner_text().strip()
                assert zh_names == ["流行抒情 4/4", "国风五声编配", "电子四拍", "四部清唱和声"], zh_names
                assert int(zh_badge) >= 4
                page.locator(".template-builtin-row[data-builtin-template-id='guofeng-pentatonic'] .template-instantiate-button").click()
                assert _wait_until(lambda: page.locator(".title-input").input_value() == "国风五声编配"), page.locator(".title-input").input_value()
                zh_id = page.locator(".project-select").evaluate("el => el.value")
                zh_project = server.project(zh_id)
                zh_tracks = [track["name"] for track in zh_project["tracks"]]
                zh_clips = _clip_names(zh_project)
                assert zh_tracks == ["人声引导", "笛声旋律", "低音弦"], zh_tracks
                assert zh_clips == ["五声引导", "五声笛声", "五声低音"], zh_clips
                assert all(not re.search(r"[A-Za-z]", name) for name in zh_tracks + zh_clips), zh_tracks + zh_clips
                assert zh_project["metadata"]["key_signature"] == {"root": 9, "scale": "minor_pentatonic"}
                assert zh_project["metadata"]["builtin_template_id"] == "guofeng-pentatonic"
                assert zh_project["chord_track"]["clips"]
                page.wait_for_selector(".track-list [data-track-id] .track-name", timeout=CHROME_TIMEOUT_MS)
                zh_headers = _track_header_metrics(page)
                assert [row["name"] for row in zh_headers] == ["人声引导", "笛声旋律", "低音弦"], zh_headers
                assert all(row["fits"] for row in zh_headers), f"zh track names must not be truncated: {zh_headers}"
                assert all(not re.search(r"[A-Za-z]", row["name"]) for row in zh_headers)
                audit["zh"] = {
                    "demo_button_tooltip": tooltip_zh,
                    "template_tab_badge": int(zh_badge),
                    "builtin_template_names": zh_names,
                    "project_title": zh_project["title"],
                    "project_id": zh_id,
                    "track_names": zh_tracks,
                    "clip_names": zh_clips,
                    "latin_in_track_or_clip_names": False,
                    "track_header_metrics": zh_headers,
                    "track_headers_all_fit": True,
                }
                expected_errors = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert expected_errors == [], expected_errors
                context.close()

                # --- en ---
                context, page, errors = _open_page(browser, server.base, lang="en")
                _open_manager(page)
                demo = page.locator("[data-testid='open-studio-demo-button']")
                tooltip_en = demo.get_attribute("title") or ""
                assert tooltip_en == "Browse built-in multi-track starter templates", tooltip_en
                demo.click()
                page.wait_for_selector(".template-builtin-row", timeout=5000)
                en_names = page.evaluate("() => Array.from(document.querySelectorAll('.template-builtin-row strong')).map(el => el.textContent.trim())")
                assert en_names == ["Pop Ballad 4/4", "Chinese Pentatonic Arrangement", "Electronic Four-on-the-Floor", "SATB A Cappella"], en_names
                page.locator(".template-builtin-row[data-builtin-template-id='guofeng-pentatonic'] .template-instantiate-button").click()
                assert _wait_until(lambda: page.locator(".title-input").input_value() == "Chinese Pentatonic Arrangement"), page.locator(".title-input").input_value()
                en_id = page.locator(".project-select").evaluate("el => el.value")
                en_project = server.project(en_id)
                en_tracks = [track["name"] for track in en_project["tracks"]]
                en_clips = _clip_names(en_project)
                assert en_tracks == ["Vocal Guide", "Dizi Lead", "Low Strings"], en_tracks
                assert en_clips == ["Pentatonic guide", "Pentatonic flute", "Pentatonic bass"], en_clips
                assert all(not re.search(r"[\u4e00-\u9fff]", name) for name in en_tracks + en_clips), en_tracks + en_clips
                assert en_project["metadata"]["key_signature"] == {"root": 9, "scale": "minor_pentatonic"}
                page.wait_for_selector(".track-list [data-track-id] .track-name", timeout=CHROME_TIMEOUT_MS)
                en_headers = _track_header_metrics(page)
                assert [row["name"] for row in en_headers] == ["Vocal Guide", "Dizi Lead", "Low Strings"], en_headers
                assert all(not re.search(r"[\u4e00-\u9fff]", row["name"]) for row in en_headers)
                audit["en"] = {
                    "demo_button_tooltip": tooltip_en,
                    "builtin_template_names": en_names,
                    "project_title": en_project["title"],
                    "project_id": en_id,
                    "track_names": en_tracks,
                    "clip_names": en_clips,
                    "cjk_in_track_or_clip_names": False,
                    "track_header_metrics": en_headers,
                }
                _merge_audit("fix3_templates_locale", audit)
                expected_errors = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert expected_errors == [], expected_errors
                context.close()
            finally:
                browser.close()


# --------------------------------------------------------------------------
# Fix 4: global key / scale pills
# --------------------------------------------------------------------------

ROOT_LABEL_METRICS_JS = """() => {
  const wrap = document.querySelector('.global-lanes-bar-key .global-key-root-select');
  if (!wrap) return null;
  const label = wrap.querySelector('.bdf-select-label');
  const chevron = wrap.querySelector('.bdf-select-chevron');
  const labelRect = label.getBoundingClientRect();
  const range = document.createRange();
  range.selectNodeContents(label);
  const textRect = range.getBoundingClientRect();
  const chevronRect = chevron.getBoundingClientRect();
  const style = getComputedStyle(label);
  return {
    text: label.textContent,
    scrollWidth: label.scrollWidth,
    clientWidth: label.clientWidth,
    labelWidth: labelRect.width,
    textLeft: textRect.left,
    textRight: textRect.right,
    textWidth: textRect.width,
    chevronLeft: chevronRect.left,
    chevronRight: chevronRect.right,
    gap: chevronRect.left - textRect.right,
    overflow: style.overflow,
    textOverflow: style.textOverflow,
    wrapWidth: wrap.getBoundingClientRect().width,
  };
}"""


def test_global_key_and_scale_pills_show_all_scales_without_clipping(tmp_path):
    _require_production_build()
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = _chrome_executable()
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    with StudioServer(tmp_path, 8866) as server:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                context, page, errors = _open_page(browser, server.base, lang="zh-CN")
                _open_template_via_library(page, "guofeng-pentatonic", "国风五声编配")
                page.wait_for_selector(".global-lanes-bar-key", timeout=CHROME_TIMEOUT_MS)
                page.wait_for_selector(".track-list [data-track-id] .track-name", timeout=CHROME_TIMEOUT_MS)
                page.wait_for_timeout(300)
                CLOSEUP_DIR.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(CLOSEUP_DIR / "05_desktop_first_screen_1440x900.png"))

                track_headers = _track_header_metrics(page)
                assert [row["name"] for row in track_headers] == ["人声引导", "笛声旋律", "低音弦"], track_headers
                assert all(row["fits"] for row in track_headers), f"zh track headers are truncated: {track_headers}"

                scale_label = page.locator(".global-lanes-bar-key .global-key-scale-select .bdf-select-label")
                scale_text = scale_label.inner_text().strip()
                assert scale_text == "小调五声", f"scale pill shows {scale_text!r}"
                assert "minor_pentatonic" not in scale_text and "_" not in scale_text

                metrics_a = page.evaluate(ROOT_LABEL_METRICS_JS)
                assert metrics_a is not None
                assert metrics_a["text"] == "A", metrics_a
                assert metrics_a["scrollWidth"] <= metrics_a["clientWidth"], f"root label overflows: {metrics_a}"
                assert metrics_a["gap"] >= 4.0, f"root text/chevron gap too small: {metrics_a}"

                region = page.evaluate(
                    """() => {
                        const key = document.querySelector('.global-lanes-bar-key').getBoundingClientRect();
                        const rail = document.querySelector('.track-list').getBoundingClientRect();
                        const rows = Array.from(document.querySelectorAll('.track-list [data-track-id]')).slice(0, 3).map(el => el.getBoundingClientRect());
                        const right = Math.max(key.right, rail.right, ...rows.map(r => r.right));
                        const bottom = Math.max(...rows.map(r => r.bottom));
                        return { left: 0, top: key.top, right, bottom };
                    }"""
                )
                root_tile = _shot_region(page, TILES_DIR / "02a_key_root_A.png", region)

                # Open the scale dropdown: all 12 modes, localized, no raw enum keys.
                page.locator(".global-lanes-bar-key .global-key-scale-select .bdf-select-native").click()
                page.wait_for_selector(".bdf-select-menu", timeout=3000)
                options = page.evaluate(
                    "() => Array.from(document.querySelectorAll('.bdf-select-menu .bdf-select-option')).map(el => el.textContent.trim())"
                )
                assert len(options) == 12, options
                assert "小调五声" in options
                assert all("_" not in label and "minor_pentatonic" not in label for label in options)
                expected_zh = ["大调", "自然小调", "和声小调", "旋律小调（上行）", "大调五声", "小调五声", "小调布鲁斯", "多利亚调式", "弗里吉亚调式", "利底亚调式", "混合利底亚调式", "洛克里亚调式"]
                assert options == expected_zh, options
                page.keyboard.press("Escape")
                page.wait_for_function("() => !document.querySelector('.bdf-select-menu')", timeout=3000)

                # Switch the root to C# and re-measure the clipped-character risk case.
                page.locator(".global-lanes-bar-key .global-key-root-select .bdf-select-native").click()
                page.wait_for_selector(".bdf-select-menu", timeout=3000)
                page.locator(".bdf-select-menu .bdf-select-option", has_text="C#").first.click()
                page.wait_for_function(
                    "() => (document.querySelector('.global-lanes-bar-key .global-key-root-select .bdf-select-label')?.textContent || '').trim() === 'C#'",
                    timeout=3000,
                )
                page.wait_for_timeout(200)
                metrics_cs = page.evaluate(ROOT_LABEL_METRICS_JS)
                assert metrics_cs is not None
                assert metrics_cs["text"] == "C#", metrics_cs
                assert metrics_cs["scrollWidth"] <= metrics_cs["clientWidth"], f"C# root label overflows: {metrics_cs}"
                assert metrics_cs["gap"] >= 4.0, f"C# text/chevron gap too small: {metrics_cs}"
                scale_after = page.locator(".global-lanes-bar-key .global-key-scale-select .bdf-select-label").inner_text().strip()
                assert scale_after == "小调五声", scale_after
                root_tile_cs = _shot_region(page, TILES_DIR / "02b_key_root_Csharp.png", region)

                from PIL import Image

                def _zoom(path: Path):
                    image = Image.open(path).convert("RGB")
                    return image.resize((image.width * 2, image.height * 2), Image.NEAREST)

                _stack_images(
                    [
                        (_zoom(TILES_DIR / "02a_key_root_A.png"), "root A / minor_pentatonic (key bar + pure-zh track headers, 2x crop)"),
                        (_zoom(TILES_DIR / "02b_key_root_Csharp.png"), "root C# / minor_pentatonic (key bar + pure-zh track headers, 2x crop)"),
                    ],
                    CLOSEUP_DIR / "02_global_key_scale_closeup.png",
                )

                _merge_audit(
                    "fix4_global_key_scale",
                    {
                        "scale_display_text": scale_text,
                        "scale_options_localized": options,
                        "scale_option_count": len(options),
                        "raw_enum_leaked": False,
                        "root_A": {
                            "text": metrics_a["text"],
                            "scrollWidth": metrics_a["scrollWidth"],
                            "clientWidth": metrics_a["clientWidth"],
                            "text_width_px": round(metrics_a["textWidth"], 2),
                            "text_right_px": round(metrics_a["textRight"], 2),
                            "chevron_left_px": round(metrics_a["chevronLeft"], 2),
                            "text_to_chevron_gap_px": round(metrics_a["gap"], 2),
                            "wrap_width_px": round(metrics_a["wrapWidth"], 2),
                        },
                        "root_Csharp": {
                            "text": metrics_cs["text"],
                            "scrollWidth": metrics_cs["scrollWidth"],
                            "clientWidth": metrics_cs["clientWidth"],
                            "text_width_px": round(metrics_cs["textWidth"], 2),
                            "text_right_px": round(metrics_cs["textRight"], 2),
                            "chevron_left_px": round(metrics_cs["chevronLeft"], 2),
                            "text_to_chevron_gap_px": round(metrics_cs["gap"], 2),
                            "wrap_width_px": round(metrics_cs["wrapWidth"], 2),
                        },
                        "zh_track_headers": track_headers,
                        "zh_track_headers_all_fit": True,
                        "clip_rects": {"root_A": root_tile, "root_Csharp": root_tile_cs},
                        "key_scale_region": region,
                    },
                )
                assert root_tile["width"] > 100 and root_tile_cs["width"] > 100
                expected_errors = [error for error in errors if "/api/events" not in error and "favicon" not in error]
                assert expected_errors == [], expected_errors
                context.close()
            finally:
                browser.close()


# --------------------------------------------------------------------------
# Fix 5: splash closeup from the real page
# --------------------------------------------------------------------------

SPLASH_SAMPLE_LOG = """[2027-01-01 22:24:01] BDF Studio 0.1.1 starting, loading local runtime
[2027-01-01 22:24:01] Reference documentation: https://tiangolo.com/docs/fastapi/lifespan-events
[2027-01-01 22:24:02] Local API ready on http://127.0.0.1:8731/api/health (startup complete)
[2027-01-01 22:24:02] Rendering engine queue idle, waiting quietly for the first request"""


def test_splash_renders_clean_copy_and_wraps_long_lines_without_breaking_words(tmp_path):
    _require_production_build()
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = _chrome_executable()
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
        try:
            page = browser.new_page(viewport={"width": 720, "height": 560}, locale="zh-CN")
            page.goto(SPLASH_HTML.as_uri(), wait_until="load")
            page.wait_for_selector("#logs-toggle", timeout=5000)
            toggle_text = page.locator("#logs-toggle").inner_text().strip()
            assert "查看技术日志 / View Technical Logs" in toggle_text
            assert "默认静默折叠" not in toggle_text
            subtitle = page.locator(".subtitle").inner_text().strip()
            assert "·" not in subtitle
            assert "AI 歌声合成与多轨音乐工作站" in subtitle
            assert "AI Singing & Multi-track Music Workstation" in subtitle

            page.locator("#logs-toggle").click()
            page.wait_for_selector("#tech-logs:not([hidden])", timeout=3000)
            page.evaluate(
                "(text) => { const pre = document.getElementById('tech-logs'); pre.textContent = text; pre.scrollTop = pre.scrollHeight; }",
                SPLASH_SAMPLE_LOG,
            )
            pre_style = page.evaluate(
                """() => {
                    const pre = document.getElementById('tech-logs');
                    const style = getComputedStyle(pre);
                    return { wordBreak: style.wordBreak, overflowWrap: style.overflowWrap, whiteSpace: style.whiteSpace };
                }"""
            )
            assert pre_style["wordBreak"] == "normal", pre_style
            assert pre_style["overflowWrap"] == "break-word", pre_style
            assert pre_style["whiteSpace"] == "pre-wrap", pre_style

            CLOSEUP_DIR.mkdir(parents=True, exist_ok=True)
            page.locator(".splash-card").screenshot(path=str(CLOSEUP_DIR / "03_splash_closeup.png"))
            page.close()
        finally:
            browser.close()
