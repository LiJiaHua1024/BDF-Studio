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
    assert conf["version"] == "0.5.0"
    assert conf["app"]["windows"][0]["backgroundColor"] == "#070b12"
    assert conf["app"]["windows"][0]["decorations"] is False
    assert conf["app"]["windows"][0]["shadow"] is True
    assert conf["app"]["windows"][0]["zoomHotkeysEnabled"] is True
    bundle = conf["bundle"]
    assert "nsis" in bundle["targets"]
    # Array syntax preserves nested Python/FFmpeg/app directories instead of flattening
    assert isinstance(bundle["resources"], list)
    assert "resources/runtime/" in bundle["resources"]
    exts = {ext for assoc in bundle["fileAssociations"] for ext in assoc["ext"]}
    assert {"ustx", "svp", "bdfproj", "openace"}.issubset(exts)

    for rel_icon in bundle["icon"]:
        assert (TAURI_DIR / rel_icon).is_file(), f"Missing icon: {rel_icon}"

    ico_path = TAURI_DIR / "icons" / "icon.ico"
    with Image.open(ico_path) as ico:
        assert ico.format == "ICO"
        assert (256, 256) in (ico.info.get("sizes") or set())

    caps = json.loads((TAURI_DIR / "capabilities" / "default.json").read_text(encoding="utf-8"))
    assert caps["local"] is True
    remote_urls = caps["remote"]["urls"]
    assert "http://127.0.0.1:*" in remote_urls
    assert "http://127.0.0.1:*/*" in remote_urls
    assert "http://localhost:*" in remote_urls
    assert "http://localhost:*/*" in remote_urls
    permissions = set(caps["permissions"])
    for req_perm in (
        "core:window:allow-start-dragging",
        "core:window:allow-internal-toggle-maximize",
        "core:window:allow-destroy",
        "core:webview:allow-set-webview-zoom",
        "allow-desktop-commands",
    ):
        assert req_perm in permissions

    build_rs = (TAURI_DIR / "build.rs").read_text(encoding="utf-8")
    assert "app_manifest" in build_rs

    perm_doc = tomllib.loads((TAURI_DIR / "permissions" / "desktop-commands.toml").read_text(encoding="utf-8"))
    allowed_desktop_cmds: set[str] = set()
    for entry in perm_doc.get("permission", []):
        if entry.get("identifier") == "allow-desktop-commands":
            allowed_desktop_cmds.update(entry.get("commands", {}).get("allow", []))

    lib_rs = (TAURI_DIR / "src" / "lib.rs").read_text(encoding="utf-8")
    handler_match = re.search(r"tauri::generate_handler!\[(.*?)\]", lib_rs, re.DOTALL)
    assert handler_match is not None, "Missing tauri::generate_handler! in src-tauri/src/lib.rs"
    handler_cmds = [line.strip().rstrip(",") for line in handler_match.group(1).splitlines() if line.strip()]
    assert handler_cmds, "No commands found inside generate_handler!"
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
    assert "#070b12" in tokens
    assert "#e8f3ff" in tokens
    assert "#00c8ff" in tokens

    index_html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "<title>BDF Studio</title>" in index_html

    components_dir = REPO_ROOT / "frontend" / "src" / "components"
    forbidden = (
        re.compile(r"ACE does not document", re.IGNORECASE),
        re.compile(r"not ACE Studio proprietary", re.IGNORECASE),
    )
    for tsx in sorted(components_dir.glob("*.tsx")):
        text = tsx.read_text(encoding="utf-8")
        for pat in forbidden:
            assert not pat.search(text), f"Legacy comparison disclaimer leaked in {tsx.name}: {pat.pattern}"

    diag = (components_dir / "SystemDiagnosticsPanel.tsx").read_text(encoding="utf-8")
    assert "Open-Source Engines & Licenses" in diag


def test_fx_display_rename_preserves_legacy_project_json_compatibility():
    by_key = {item["key"]: item for item in BUILTIN_EFFECTS}
    assert by_key["little_compressor"]["name"] == "Vocal Comp"
    assert by_key["little_reverb"]["name"] == "Studio Reverb"
    assert by_key["little_limiter"]["name"] == "Master Limiter"
    assert by_key["little_compressor"]["vendor"] == "BDF Studio"

    # Legacy project JSON using Untitled OpenACE Project + little_* type keys still validates cleanly
    legacy_payload = {
        "title": "Untitled OpenACE Project",
        "tracks": [
            {
                "name": "Vocal",
                "type": "vocal",
                "effects": [
                    {"type": "little_compressor"},
                    {"type": "little_reverb"},
                    {"type": "little_limiter"},
                ],
            }
        ],
    }
    proj = Project.model_validate(legacy_payload)
    assert proj.title == "Untitled OpenACE Project"
    assert isinstance(proj.tracks[0], Track)
    assert [fx.type for fx in proj.tracks[0].effects] == ["little_compressor", "little_reverb", "little_limiter"]
    assert all(isinstance(fx, EffectInstance) for fx in proj.tracks[0].effects)
