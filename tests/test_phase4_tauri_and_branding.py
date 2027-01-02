"""Phase 4 tests: Tauri v2 bundle config, icon assets, BDF Studio branding, and compliance guardrails."""
from __future__ import annotations

import json
import re
from pathlib import Path

import tomllib
from PIL import Image

from bdf_studio.core.fx_library import BUILTIN_EFFECTS
from bdf_studio.core.models import EffectInstance, Project, Track

REPO_ROOT = Path(__file__).resolve().parents[1]
TAURI_DIR = REPO_ROOT / "src-tauri"


def test_tauri_v2_manifest_capabilities_and_icons_valid():
    conf = json.loads((TAURI_DIR / "tauri.conf.json").read_text(encoding="utf-8"))
    assert conf["productName"] == "BDF Studio"
    assert conf["version"] == "0.2.0"
    assert conf["app"]["windows"][0]["backgroundColor"] == "#070b12"
    assert conf["app"]["windows"][0]["decorations"] is False
    assert conf["app"]["windows"][0]["shadow"] is True
    assert conf["app"]["windows"][0]["zoomHotkeysEnabled"] is True
    bundle = conf["bundle"]
    # Windows packaging is built by Inno Setup 7 (src-tauri/windows/bdf-studio.iss) via `tauri build --no-bundle`.
    iss_path = TAURI_DIR / "windows" / "bdf-studio.iss"
    assert iss_path.is_file(), "Missing Inno Setup installer script"
    iss_raw = iss_path.read_bytes()
    assert iss_raw.startswith(b"\xef\xbb\xbf"), "bdf-studio.iss must use UTF-8 BOM for Simplified Chinese strings"
    iss_text = iss_raw.decode("utf-8-sig")
    assert "PrivilegesRequired=lowest" in iss_text
    assert "WizardStyle=modern dynamic windows11" in iss_text
    assert "ChineseSimplified.isl" in iss_text
    for ext in (".bdfproj", ".ustx", ".svp"):
        assert f"Software\\Classes\\{ext}" in iss_text
    # Array syntax preserves nested Python/FFmpeg/app directories instead of flattening
    assert isinstance(bundle["resources"], list)
    assert "resources/runtime/" in bundle["resources"]
    exts = {ext for assoc in bundle["fileAssociations"] for ext in assoc["ext"]}
    assert {"ustx", "svp", "bdfproj"}.issubset(exts)
    assert ("open" + "ace") not in exts

    for rel_icon in bundle["icon"]:
        assert (TAURI_DIR / rel_icon).is_file(), f"Missing icon: {rel_icon}"

    ico_path = TAURI_DIR / "icons" / "icon.ico"
    res_ico_path = REPO_ROOT / "bdf_studio" / "resources" / "icons" / "bdf-studio-icon.ico"
    web_ico_path = REPO_ROOT / "frontend" / "public" / "favicon.ico"
    assert res_ico_path.is_file(), "Missing Python resource icon"
    assert web_ico_path.is_file(), "Missing frontend favicon.ico"
    ico_bytes = ico_path.read_bytes()
    assert res_ico_path.read_bytes() == ico_bytes
    assert web_ico_path.read_bytes() == ico_bytes

    expected_sizes = {
        (16, 16), (20, 20), (24, 24), (32, 32), (40, 40),
        (48, 48), (64, 64), (128, 128), (256, 256),
    }
    with Image.open(ico_path) as ico:
        assert ico.format == "ICO"
        assert expected_sizes.issubset(set(ico.info.get("sizes") or ()))
        ico.size = (32, 32)
        ico.load()
        ico_32 = ico.convert("RGBA").tobytes()
    with Image.open(TAURI_DIR / "icons" / "32x32.png") as png32:
        assert png32.size == (32, 32)
        assert png32.convert("RGBA").tobytes() == ico_32

    assert not (TAURI_DIR / "capabilities" / "default.json").exists(), "wildcard default.json should be split"
    splash_caps = json.loads((TAURI_DIR / "capabilities" / "splash.json").read_text(encoding="utf-8"))
    assert splash_caps["windows"] == ["main"]
    assert splash_caps["local"] is True
    assert "remote" not in splash_caps
    assert "allow-splash-commands" in splash_caps["permissions"]

    main_caps = json.loads((TAURI_DIR / "capabilities" / "main.json").read_text(encoding="utf-8"))
    assert main_caps["windows"] == ["main"]
    assert main_caps["local"] is False
    remote_urls = main_caps["remote"]["urls"]
    assert "http://127.0.0.1:*" in remote_urls
    assert "http://127.0.0.1:*/*" in remote_urls
    assert "http://localhost:*" in remote_urls
    assert "http://localhost:*/*" in remote_urls
    permissions = set(main_caps["permissions"])
    for req_perm in (
        "core:window:allow-start-dragging",
        "core:window:allow-internal-toggle-maximize",
        "core:webview:allow-set-webview-zoom",
        "allow-desktop-commands",
    ):
        assert req_perm in permissions
    assert "core:window:allow-destroy" not in permissions
    assert "core:window:allow-destroy" not in set(splash_caps["permissions"])

    sub_caps = json.loads((TAURI_DIR / "capabilities" / "subwindows.json").read_text(encoding="utf-8"))
    assert sub_caps["windows"] == ["sub_mixer", "sub_video", "sub_setup", "sub_jobs"]
    assert sub_caps["local"] is False
    expected_loopback_urls = {
        "http://127.0.0.1:*",
        "http://127.0.0.1:*/*",
        "http://localhost:*",
        "http://localhost:*/*",
    }
    sub_remote_urls = sub_caps["remote"]["urls"]
    assert len(sub_remote_urls) > 0
    assert set(sub_remote_urls) == expected_loopback_urls
    sub_permissions = set(sub_caps["permissions"])
    assert "core:window:allow-destroy" not in sub_permissions
    assert "allow-subwindow-commands" in sub_permissions
    assert "allow-desktop-commands" not in sub_permissions
    assert "dialog:default" not in sub_permissions

    build_rs = (TAURI_DIR / "build.rs").read_text(encoding="utf-8")
    assert "app_manifest" in build_rs

    perm_doc = tomllib.loads((TAURI_DIR / "permissions" / "desktop-commands.toml").read_text(encoding="utf-8"))
    perm_by_id = {
        entry["identifier"]: set(entry.get("commands", {}).get("allow", []))
        for entry in perm_doc.get("permission", [])
    }
    allowed_desktop_cmds = perm_by_id["allow-desktop-commands"]
    assert "desktop_close_subwindow" not in perm_by_id["allow-subwindow-commands"]
    assert "desktop_launch_update_installer" not in perm_by_id["allow-subwindow-commands"]
    assert "desktop_launch_update_installer" not in perm_by_id["allow-splash-commands"]
    assert "desktop_resolve_close" not in perm_by_id["allow-splash-commands"]

    lib_rs = (TAURI_DIR / "src" / "lib.rs").read_text(encoding="utf-8")
    handler_match = re.search(r"tauri::generate_handler!\[(.*?)\]", lib_rs, re.DOTALL)
    assert handler_match is not None, "Missing tauri::generate_handler! in src-tauri/src/lib.rs"
    handler_cmds = [line.strip().rstrip(",") for line in handler_match.group(1).splitlines() if line.strip()]
    assert len(handler_cmds) == 23, f"Expected exactly 23 Tauri IPC commands, got {len(handler_cmds)}"
    for cmd_name in handler_cmds:
        assert cmd_name in allowed_desktop_cmds, f"Command {cmd_name} missing from permissions/desktop-commands.toml"
    for cmd_name in (
        "desktop_set_dirty",
        "desktop_ack_close_prompt",
        "desktop_start_dragging",
        "desktop_set_zoom",
    ):
        assert cmd_name in lib_rs

    cargo = (TAURI_DIR / "Cargo.toml").read_text(encoding="utf-8")
    assert 'name = "bdf-studio"' in cargo
    splash = (TAURI_DIR / "splash" / "index.html").read_text(encoding="utf-8")
    assert "#070b12" in splash
    assert "BDF Studio" in splash


def test_bdf_studio_branding_palette_and_compliance_guardrails():
    tokens = (REPO_ROOT / "frontend" / "src" / "styles" / "tokens.css").read_text(encoding="utf-8").lower()
    assert "#080c14" in tokens
    assert "#e8f3ff" in tokens
    assert "#00c8ff" in tokens

    index_html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "<title>BDF Studio</title>" in index_html

    components_dir = REPO_ROOT / "frontend" / "src" / "components"
    forbidden = (
        re.compile(r"ACE does not document", re.IGNORECASE),
        re.compile(r"not ACE " + r"Studio proprietary", re.IGNORECASE),
    )
    for tsx in sorted(components_dir.glob("*.tsx")):
        text = tsx.read_text(encoding="utf-8")
        for pat in forbidden:
            assert not pat.search(text), f"Legacy comparison disclaimer leaked in {tsx.name}: {pat.pattern}"

    diag = (components_dir / "SystemDiagnosticsPanel.tsx").read_text(encoding="utf-8")
    assert "Open-Source Engines & Licenses" in diag


def test_fx_display_rename_preserves_legacy_project_json_compatibility():
    by_key = {item["key"]: item for item in BUILTIN_EFFECTS}
    assert by_key["vocal_compressor"]["name"] == "Vocal Comp"
    assert by_key["studio_reverb"]["name"] == "Studio Reverb"
    assert by_key["master_limiter"]["name"] == "Master Limiter"
    assert by_key["vocal_compressor"]["vendor"] == "BDF Studio"

    # Canonical project JSON using BDF Studio title + FX type keys validates cleanly
    legacy_payload = {
        "title": "Untitled BDF Studio Project",
        "tracks": [
            {
                "name": "Vocal",
                "type": "vocal",
                "effects": [
                    {"type": "vocal_compressor"},
                    {"type": "studio_reverb"},
                    {"type": "master_limiter"},
                ],
            }
        ],
    }
    proj = Project.model_validate(legacy_payload)
    assert proj.title == "Untitled BDF Studio Project"
    assert isinstance(proj.tracks[0], Track)
    assert [fx.type for fx in proj.tracks[0].effects] == ["vocal_compressor", "studio_reverb", "master_limiter"]
    assert all(isinstance(fx, EffectInstance) for fx in proj.tracks[0].effects)
