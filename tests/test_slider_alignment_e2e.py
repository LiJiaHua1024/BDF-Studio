"""Real-browser Playwright geometry regression tests for sliders, faders, and mixer dB scales."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import (
    default_browser_executable,
    default_chromium_launch_args,
    dismiss_first_run_welcome,
    loopback_auth_headers,
    show_global_lanes,
)

ROOT = Path(__file__).resolve().parent.parent
TOLERANCE_PX = 1.5


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(base: str, timeout_s: float = 15.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers())
            if r.status_code == 200:
                return
        except Exception:
            time.sleep(0.15)
    raise RuntimeError(f"server at {base} did not become healthy")


_MEASURE_SLIDER_JS = r"""
(selectorOrIndex) => {
  const input = typeof selectorOrIndex === 'string'
    ? document.querySelector(selectorOrIndex)
    : selectorOrIndex;
  if (!input) return { ok: false, reason: 'missing input' };
  const root = input.closest('.bdf-slider');
  if (!root) return { ok: false, reason: 'missing .bdf-slider' };
  const wrap = root.querySelector('.bdf-slider-track-wrap');
  const track = root.querySelector('.bdf-slider-track');
  const fill = root.querySelector('.bdf-slider-fill');
  const thumb = root.querySelector('.bdf-slider-thumb');
  if (!wrap || !track || !fill || !thumb) return { ok: false, reason: 'missing sub-element' };

  const wrapRect = wrap.getBoundingClientRect();
  const trackRect = track.getBoundingClientRect();
  const fillRect = fill.getBoundingClientRect();
  const thumbRect = thumb.getBoundingClientRect();
  const nativeRect = input.getBoundingClientRect();
  const trackStyle = getComputedStyle(track);
  const thumbStyle = getComputedStyle(thumb);

  const bTop = parseFloat(trackStyle.borderTopWidth) || 0;
  const bBottom = parseFloat(trackStyle.borderBottomWidth) || 0;
  const bLeft = parseFloat(trackStyle.borderLeftWidth) || 0;
  const bRight = parseFloat(trackStyle.borderRightWidth) || 0;

  const padTop = trackRect.top + bTop;
  const padBottom = trackRect.bottom - bBottom;
  const padLeft = trackRect.left + bLeft;
  const padRight = trackRect.right - bRight;
  const padHeight = Math.max(0, padBottom - padTop);
  const padWidth = Math.max(0, padRight - padLeft);

  const min = parseFloat(input.min || '0');
  const max = parseFloat(input.max || '1');
  const value = parseFloat(input.value || '0');
  const span = Math.max(1e-9, max - min);
  const pct = Math.max(0, Math.min(1, (value - min) / span));
  const midPct = Math.max(0, Math.min(1, (0 - min) / span));
  const isVertical = root.classList.contains('bdf-slider-vertical');

  const thumbCenterX = thumbRect.left + thumbRect.width / 2;
  const thumbCenterY = thumbRect.top + thumbRect.height / 2;

  return {
    ok: true,
    isVertical,
    ariaLabel: input.getAttribute('aria-label') || '',
    min,
    max,
    value,
    pct,
    midPct,
    thumbTopStyle: thumbStyle.top,
    thumbCenterX,
    thumbCenterY,
    wrapRect: { left: wrapRect.left, right: wrapRect.right, top: wrapRect.top, bottom: wrapRect.bottom, width: wrapRect.width, height: wrapRect.height },
    trackRect: { left: trackRect.left, right: trackRect.right, top: trackRect.top, bottom: trackRect.bottom, width: trackRect.width, height: trackRect.height },
    padBox: { left: padLeft, right: padRight, top: padTop, bottom: padBottom, width: padWidth, height: padHeight },
    fillRect: { left: fillRect.left, right: fillRect.right, top: fillRect.top, bottom: fillRect.bottom, width: fillRect.width, height: fillRect.height },
    thumbRect: { left: thumbRect.left, right: thumbRect.right, top: thumbRect.top, bottom: thumbRect.bottom, width: thumbRect.width, height: thumbRect.height },
    nativeRect: { left: nativeRect.left, right: nativeRect.right, top: nativeRect.top, bottom: nativeRect.bottom, width: nativeRect.width, height: nativeRect.height },
  };
}
"""


def _set_range_value(page, locator, value: float) -> None:
    locator.evaluate(
        """(el, val) => {
          const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
          setter.call(el, String(val));
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        value,
    )
    page.wait_for_timeout(80)


def _assert_slider_geometry(page, locator, *, bipolar: bool = False, check_hover: bool = True, label: str = "") -> dict:
    tag = label or locator.get_attribute("aria-label") or "slider"
    m = locator.evaluate(_MEASURE_SLIDER_JS)
    assert m["ok"], f"{tag}: measurement failed ({m})"

    pad = m["padBox"]
    fill = m["fillRect"]
    thumb = m["thumbRect"]
    wrap = m["wrapRect"]
    native = m["nativeRect"]

    assert native["width"] >= wrap["width"] - TOLERANCE_PX, f"{tag}: native hitbox narrower than track-wrap ({native} vs {wrap})"
    assert native["height"] >= wrap["height"] - TOLERANCE_PX, f"{tag}: native hitbox shorter than track-wrap ({native} vs {wrap})"

    if m["isVertical"]:
        assert pad["height"] > 10, f"{tag}: collapsed vertical track ({pad})"
        expected_y = pad["bottom"] - pad["height"] * m["pct"]
        assert abs(m["thumbCenterY"] - expected_y) <= TOLERANCE_PX, (
            f"{tag} val={m['value']} (pct={m['pct']:.3f}): thumbCenterY={m['thumbCenterY']:.2f} vs expected={expected_y:.2f} (top={m['thumbTopStyle']})"
        )
        assert fill["bottom"] <= pad["bottom"] + TOLERANCE_PX, f"{tag}: vertical fill exceeds bottom"
        assert fill["top"] >= pad["top"] - TOLERANCE_PX, f"{tag}: vertical fill exceeds top"
        if m["pct"] > 0.001 and not bipolar:
            assert abs(fill["top"] - m["thumbCenterY"]) <= TOLERANCE_PX, (
                f"{tag} val={m['value']}: vertical fill top={fill['top']:.2f} != thumbCenterY={m['thumbCenterY']:.2f}"
            )
            assert abs(fill["bottom"] - pad["bottom"]) <= TOLERANCE_PX, (
                f"{tag} val={m['value']}: vertical fill bottom={fill['bottom']:.2f} != padBottom={pad['bottom']:.2f}"
            )
        assert thumb["top"] >= wrap["top"] - TOLERANCE_PX and thumb["bottom"] <= wrap["bottom"] + TOLERANCE_PX, (
            f"{tag}: vertical thumb escapes track-wrap ({thumb} vs {wrap})"
        )
    else:
        assert pad["width"] > 10, f"{tag}: collapsed horizontal track ({pad})"
        expected_x = pad["left"] + pad["width"] * m["pct"]
        assert abs(m["thumbCenterX"] - expected_x) <= TOLERANCE_PX, (
            f"{tag} val={m['value']} (pct={m['pct']:.3f}): thumbCenterX={m['thumbCenterX']:.2f} vs expected={expected_x:.2f}"
        )
        assert fill["left"] >= pad["left"] - TOLERANCE_PX, f"{tag}: horizontal fill exceeds left"
        assert fill["right"] <= pad["right"] + TOLERANCE_PX, f"{tag}: horizontal fill exceeds right"
        if bipolar:
            mid_x = pad["left"] + pad["width"] * m["midPct"]
            if m["pct"] < m["midPct"] - 0.005:
                assert abs(fill["left"] - m["thumbCenterX"]) <= TOLERANCE_PX, (
                    f"{tag} bipolar val={m['value']}: fill left={fill['left']:.2f} != thumbCenterX={m['thumbCenterX']:.2f}"
                )
                assert abs(fill["right"] - mid_x) <= TOLERANCE_PX, (
                    f"{tag} bipolar val={m['value']}: fill right={fill['right']:.2f} != midX={mid_x:.2f}"
                )
            elif m["pct"] > m["midPct"] + 0.005:
                assert abs(fill["left"] - mid_x) <= TOLERANCE_PX, (
                    f"{tag} bipolar val={m['value']}: fill left={fill['left']:.2f} != midX={mid_x:.2f}"
                )
                assert abs(fill["right"] - m["thumbCenterX"]) <= TOLERANCE_PX, (
                    f"{tag} bipolar val={m['value']}: fill right={fill['right']:.2f} != thumbCenterX={m['thumbCenterX']:.2f}"
                )
            else:
                assert fill["width"] <= TOLERANCE_PX, f"{tag} bipolar centered should have ~0 fill width, got {fill['width']:.2f}"
        elif m["pct"] > 0.001:
            assert abs(fill["right"] - m["thumbCenterX"]) <= TOLERANCE_PX, (
                f"{tag} val={m['value']}: horizontal fill right={fill['right']:.2f} != thumbCenterX={m['thumbCenterX']:.2f}"
            )
            assert abs(fill["left"] - pad["left"]) <= TOLERANCE_PX, (
                f"{tag} val={m['value']}: horizontal fill left={fill['left']:.2f} != padLeft={pad['left']:.2f}"
            )

    if check_hover:
        locator.hover()
        page.wait_for_timeout(160)
        mh = locator.evaluate(_MEASURE_SLIDER_JS)
        assert abs(mh["thumbCenterX"] - m["thumbCenterX"]) <= TOLERANCE_PX, (
            f"{tag}: hover shifted thumbCenterX from {m['thumbCenterX']:.2f} to {mh['thumbCenterX']:.2f}"
        )
        assert abs(mh["thumbCenterY"] - m["thumbCenterY"]) <= TOLERANCE_PX, (
            f"{tag}: hover shifted thumbCenterY from {m['thumbCenterY']:.2f} to {mh['thumbCenterY']:.2f}"
        )
        page.mouse.move(4, 4)
        page.wait_for_timeout(100)
    return m


def _assert_db_scale_aligned(strip_locator, *, label: str) -> None:
    data = strip_locator.evaluate(
        """strip => {
          const scale = strip.querySelector('.channel-db-scale');
          const track = strip.querySelector('.channel-vertical-fader .bdf-slider-track');
          if (!scale || !track) return { ok: false };
          const trackRect = track.getBoundingClientRect();
          const st = getComputedStyle(track);
          const padTop = trackRect.top + (parseFloat(st.borderTopWidth) || 0);
          const padBottom = trackRect.bottom - (parseFloat(st.borderBottomWidth) || 0);
          const padHeight = padBottom - padTop;
          const marks = [...scale.querySelectorAll('[data-db-mark]')].map(el => {
            const r = el.getBoundingClientRect();
            return {
              label: el.getAttribute('data-db-mark'),
              centerY: r.top + r.height / 2,
              top: r.top,
              bottom: r.bottom,
            };
          });
          return { ok: true, padTop, padBottom, padHeight, marks };
        }"""
    )
    assert data["ok"], f"{label}: missing .channel-db-scale or track"
    expected_pcts = {"+6": 1.0, "0": 0.5, "-6": 0.25, "-12": 0.125, "-∞": 0.0}
    marks = {item["label"]: item for item in data["marks"]}
    assert set(marks.keys()) == set(expected_pcts.keys()), f"{label}: unexpected db marks {marks.keys()}"
    for mark_label, pct in expected_pcts.items():
        expected_y = data["padBottom"] - data["padHeight"] * pct
        actual_y = marks[mark_label]["centerY"]
        assert abs(actual_y - expected_y) <= TOLERANCE_PX, (
            f"{label}: dB mark '{mark_label}' centerY={actual_y:.2f} vs expected={expected_y:.2f}"
        )


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_all_slider_types_and_mixer_db_scale_geometry(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    port = _pick_free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_HOST"] = "127.0.0.1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    shot_dir_env = os.environ.get("BDF_SLIDER_SHOT_DIR", "").strip()
    shot_dir = Path(shot_dir_env) if shot_dir_env else None
    if shot_dir:
        shot_dir.mkdir(parents=True, exist_ok=True)

    try:
        _wait_health(base)
        headers = loopback_auth_headers()
        created = httpx.post(f"{base}/api/projects", json={"title": "Slider Geometry QA"}, headers=headers)
        assert created.status_code == 200
        project = created.json()
        track_id = project["tracks"][0]["id"]
        project["tracks"][0]["effects"] = [
            {
                "id": "fx_eq_qa",
                "type": "eq3",
                "active": True,
                "bypassed": False,
                "eq3": {
                    "low": {"frequency_hz": 200, "gain_db": 0, "q": 0.707},
                    "mid": {"frequency_hz": 1000, "gain_db": 0, "q": 0.9},
                    "high": {"frequency_hz": 6000, "gain_db": 0, "q": 0.707},
                },
            }
        ]
        project["buses"] = [
            {
                "id": "bus_qa",
                "type": "bus",
                "name": "Bus QA",
                "color": "#38bdf8",
                "mute": False,
                "volume": 1.0,
                "pan": 0.0,
                "effects": [],
                "output_target": "master",
                "sends": [],
            }
        ]
        saved = httpx.put(f"{base}/api/projects/{project['id']}", json=project, headers=headers)
        assert saved.status_code == 200

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=default_chromium_launch_args())
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            dismiss_first_run_welcome(page)
            show_global_lanes(page)
            page.add_init_script("localStorage.setItem('bdf_studio_mixer_open', 'on')")
            page.add_init_script("localStorage.setItem('bdf_studio_mixer_height', '348')")
            page.add_init_script(f"localStorage.setItem('bdf_studio_current_project_id', '{project['id']}')")

            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".mixer-panel .channel-vertical-fader", timeout=10000)
            page.wait_for_timeout(300)

            # 1. Track header horizontal slider & chord lane slider hitbox/alignment
            header_slider = page.locator(".track-header-volume .bdf-slider-native").first
            for val in (0.0, 0.5, 1.0, 1.5, 2.0):
                _set_range_value(page, header_slider, val)
                _assert_slider_geometry(page, header_slider, check_hover=(val == 1.0), label=f"track-header@{val}")

            chord_slider = page.locator(".chord-lane-controls .bdf-slider-native").first
            if chord_slider.count() > 0 and chord_slider.is_visible():
                for val in (0.0, 1.0, 2.0):
                    _set_range_value(page, chord_slider, val)
                    _assert_slider_geometry(page, chord_slider, check_hover=(val == 1.0), label=f"chord-lane@{val}")

            # 2. Mixer channel strip vertical fader (0%, 25%, 50%, 75%, 100%) + dB scale alignment
            track_strip = page.locator(f'.mixer-strip[data-track-id="{track_id}"]').first
            if track_strip.count() == 0:
                track_strip = page.locator(".mixer-panel .mixer-strip").first
            track_fader = track_strip.locator(".channel-vertical-fader .bdf-slider-native").first
            _assert_db_scale_aligned(track_strip, label="mixer-track-strip")

            for val in (0.0, 0.5, 1.0, 1.5, 2.0):
                _set_range_value(page, track_fader, val)
                m = _assert_slider_geometry(page, track_fader, check_hover=(val in (0.5, 1.0, 1.5)), label=f"mixer-track-fader@{val}")
                if val == 1.0:
                    zero_mark_y = track_strip.locator('.channel-db-scale [data-db-mark="0"]').evaluate(
                        "el => { const r = el.getBoundingClientRect(); return r.top + r.height / 2; }"
                    )
                    assert abs(m["thumbCenterY"] - zero_mark_y) <= TOLERANCE_PX, (
                        f"0 dB thumb ({m['thumbCenterY']:.2f}) does not point at '0' mark ({zero_mark_y:.2f})"
                    )

            # 3. Master strip vertical fader & dB scale
            master_strip = page.locator(".mixer-master-strip").first
            master_fader = master_strip.locator(".channel-vertical-fader .bdf-slider-native").first
            _assert_db_scale_aligned(master_strip, label="mixer-master-strip")
            for val in (0.0, 0.5, 1.0, 1.5, 2.0):
                _set_range_value(page, master_fader, val)
                _assert_slider_geometry(page, master_fader, check_hover=(val == 1.0), label=f"mixer-master-fader@{val}")

            # 4. Bus strip vertical fader
            bus_fader = page.locator(".mixer-bus-strip .channel-vertical-fader .bdf-slider-native").first
            for val in (0.0, 0.5, 1.0, 2.0):
                _set_range_value(page, bus_fader, val)
                _assert_slider_geometry(page, bus_fader, check_hover=(val == 1.0), label=f"mixer-bus-fader@{val}")

            # 5. Mixer pan bipolar horizontal slider (-1, -0.5, 0, +0.5, +1)
            pan_slider = track_strip.locator(".mixer-pan-bar .bdf-slider-native").first
            for val in (-1.0, -0.5, 0.0, 0.5, 1.0):
                _set_range_value(page, pan_slider, val)
                _assert_slider_geometry(page, pan_slider, bipolar=True, check_hover=(val == 0.5), label=f"mixer-pan@{val}")

            # Capture visual review screenshots at -6 dB, 0 dB, and +3 dB
            if shot_dir:
                mixer_el = page.locator(".v2-mixer-bottom-dock, .mixer-panel").first
                for shot_name, vol in (
                    ("mixer_minus6db.png", 0.5),
                    ("mixer_0db.png", 1.0),
                    ("mixer_plus3db.png", 1.41),
                ):
                    _set_range_value(page, track_fader, vol)
                    _set_range_value(page, master_fader, vol)
                    _set_range_value(page, bus_fader, vol)
                    _set_range_value(page, pan_slider, 0.0 if vol == 1.0 else (-0.5 if vol < 1.0 else 0.5))
                    page.wait_for_timeout(120)
                    mixer_el.screenshot(path=str(shot_dir / shot_name))

            # 6. FX drawer bipolar EQ slider & hitbox width regression (fx-band CSS specificity)
            track_strip.locator(".fx-btn").first.click()
            page.wait_for_selector(".mixer-fx-drawer .fx-eq-expand-btn", timeout=5000)
            page.locator(".mixer-fx-drawer .fx-eq-expand-btn").first.click()
            page.wait_for_selector(".mixer-fx-drawer .fx-gain-row .bdf-slider-native", timeout=5000)
            eq_gain = page.locator(".mixer-fx-drawer .fx-gain-row .bdf-slider-native").first
            for val in (-24.0, -12.0, 0.0, 12.0, 24.0):
                _set_range_value(page, eq_gain, val)
                _assert_slider_geometry(page, eq_gain, bipolar=True, check_hover=(val == 12.0), label=f"fx-eq-gain@{val}")

            # 6b. Check compact minimum mixer height (236px): dB scale & fader remain aligned
            page.evaluate(
                """() => {
                  const dock = document.querySelector('.v2-mixer-bottom-dock');
                  if (dock) dock.style.height = '236px';
                }"""
            )
            page.wait_for_timeout(150)
            _assert_db_scale_aligned(track_strip, label="mixer-track-strip-min-height")
            _set_range_value(page, track_fader, 1.0)
            _assert_slider_geometry(page, track_fader, check_hover=False, label="mixer-track-fader-min-height@1.0")

            # 7. Standalone mixer subwindow page check
            sub_page = browser.new_page(viewport={"width": 980, "height": 560})
            sub_page.goto(f"{base}/?window=mixer&project={project['id']}", wait_until="networkidle")
            sub_page.wait_for_selector(".mixer-panel .channel-vertical-fader", timeout=10000)
            sub_page.wait_for_timeout(200)
            sub_track_strip = sub_page.locator(".mixer-panel .mixer-strip").first
            _assert_db_scale_aligned(sub_track_strip, label="subwindow-mixer-strip")
            sub_fader = sub_track_strip.locator(".channel-vertical-fader .bdf-slider-native").first
            for val in (0.0, 0.5, 1.0, 1.5, 2.0):
                _set_range_value(sub_page, sub_fader, val)
                _assert_slider_geometry(sub_page, sub_fader, check_hover=(val == 1.0), label=f"sub-mixer-fader@{val}")
            sub_page.close()

            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
