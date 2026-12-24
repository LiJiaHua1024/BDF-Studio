"""Create per-user Windows desktop and Start Menu shortcuts for BDF Studio."""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from bdf_studio.core.platform_utils import env_get, is_windows, subprocess_no_window_kwargs

APP_SHORTCUT_NAME = "BDF Studio"

_WINDOWS_RESERVED_SHORTCUT_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def _validate_shortcut_name(name: str) -> str:
    cleaned = str(name or "").strip()
    if not cleaned or len(cleaned) > 120:
        raise ValueError("shortcut name must be 1-120 characters")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned or "\x00" in cleaned:
        raise ValueError("shortcut name must be a single filename without path separators or traversal")
    if any(ch in '<>:"|?*' or ord(ch) < 32 for ch in cleaned):
        raise ValueError("shortcut name contains illegal filename characters")
    if cleaned in {".", ".."} or cleaned.endswith("."):
        raise ValueError("shortcut name is invalid")
    if cleaned.split(".", 1)[0].strip().upper() in _WINDOWS_RESERVED_SHORTCUT_NAMES:
        raise ValueError("shortcut name uses a reserved Windows device name")
    return cleaned


def _validate_shortcut_port(port: int) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("shortcut port must be an integer between 1 and 65535")
    return port


def _validate_shortcut_host(host: str) -> str:
    cleaned = str(host or "").strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError("shortcut host must be a non-empty host string without whitespace")
    return cleaned


def package_icon_path() -> Path:
    """Return the bundled multi-size Windows BDF Studio icon."""
    return Path(__file__).resolve().parents[1] / "resources" / "icons" / "bdf-studio-icon.ico"


def preferred_windows_pythonw(executable: str | Path | None = None) -> Path:
    """Prefer the console-less pythonw.exe sibling of the active Windows Python executable."""
    python = Path(executable or sys.executable)
    if python.name.lower() == "pythonw.exe":
        return python
    pythonw = python.with_name("pythonw.exe")
    return pythonw if pythonw.exists() else python


def shortcut_target_arguments(host: str = "127.0.0.1", port: int = 8787) -> str:
    """Return Windows command-line arguments for launching the local BDF Studio server in browser mode."""
    clean_host = _validate_shortcut_host(host)
    clean_port = _validate_shortcut_port(port)
    return subprocess.list2cmdline(["-m", "bdf_studio.server.app", "--host", clean_host, "--port", str(clean_port), "--open-browser"])


def build_shortcut_plan(
    *,
    working_directory: str | Path,
    host: str = "127.0.0.1",
    port: int = 8787,
    executable: str | Path | None = None,
    name: str = APP_SHORTCUT_NAME,
) -> dict[str, Any]:
    """Build the platform-independent shortcut plan used by dry runs and real installation."""
    clean_name = _validate_shortcut_name(name)
    clean_host = _validate_shortcut_host(host)
    clean_port = _validate_shortcut_port(port)
    target = preferred_windows_pythonw(executable)
    icon = package_icon_path()
    return {
        "name": clean_name,
        "target": str(target),
        "uses_pythonw": target.name.lower() == "pythonw.exe",
        "arguments": shortcut_target_arguments(clean_host, clean_port),
        "working_directory": str(Path(working_directory)),
        "icon": str(icon),
        "icon_exists": icon.exists(),
    }


def _ps_quote(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def build_shortcut_powershell(
    plan: dict[str, Any],
    *,
    desktop: bool = True,
    start_menu: bool = True,
) -> str:
    """Build the WScript.Shell PowerShell script that creates the requested .lnk files."""
    if not desktop and not start_menu:
        raise ValueError("at least one shortcut location must be selected")
    target = _ps_quote(plan["target"])
    arguments = _ps_quote(plan["arguments"])
    workdir = _ps_quote(plan["working_directory"])
    icon = _ps_quote(plan["icon"])
    link_name = _ps_quote(f"{plan['name']}.lnk")
    blocks = [
        "$ErrorActionPreference = 'Stop'",
        "$shell = New-Object -ComObject WScript.Shell",
        "$results = @()",
    ]
    for location, folder_expression in (
        ("desktop", "[Environment]::GetFolderPath('Desktop')"),
        ("start_menu", "[Environment]::GetFolderPath('Programs')"),
    ):
        if (location == "desktop" and not desktop) or (location == "start_menu" and not start_menu):
            continue
        variable = f"${location}Link"
        blocks.extend([
            f"{variable} = Join-Path ({folder_expression}) {link_name}",
            f"$shortcut = $shell.CreateShortcut({variable})",
            f"$shortcut.TargetPath = {target}",
            f"$shortcut.Arguments = {arguments}",
            f"$shortcut.WorkingDirectory = {workdir}",
            f"$shortcut.IconLocation = {icon} + ',0'",
            "$shortcut.Description = 'BDF Studio local AI music workstation'",
            "$shortcut.WindowStyle = 1",
            "$shortcut.Save()",
            f"$results += [pscustomobject]@{{ location = '{location}'; path = [string]{variable}; created = $true }}",
        ])
    blocks.append("@($results) | ConvertTo-Json -Compress")
    return "\r\n".join(blocks) + "\r\n"


def encode_powershell_command(script: str) -> str:
    """Encode a PowerShell script for robust ``-EncodedCommand`` invocation."""
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def _win32_known_folder(csidl: int) -> Path | None:
    if not is_windows():
        return None
    try:
        import ctypes
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        hr = ctypes.windll.shell32.SHGetFolderPathW(None, int(csidl), None, 0, buf)
        if hr == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        return None
    return None


def _planned_windows_locations(name: str) -> dict[str, str]:
    clean_name = _validate_shortcut_name(name)
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    desktop_dir = _win32_known_folder(0x0010)
    if desktop_dir is None:
        onedrive_desktop = home / "OneDrive" / "Desktop"
        desktop_dir = onedrive_desktop if onedrive_desktop.is_dir() else (home / "Desktop")
    else:
        onedrive_override = home / "OneDrive" / "Desktop"
        if onedrive_override.is_dir() and not str(desktop_dir).lower().startswith(str(home).lower()):
            desktop_dir = onedrive_override
    programs_dir = _win32_known_folder(0x0002) or (appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return {
        "desktop": str(desktop_dir / f"{clean_name}.lnk"),
        "start_menu": str(programs_dir / f"{clean_name}.lnk"),
    }


def install_desktop_shortcuts(
    *,
    working_directory: str | Path,
    host: str = "127.0.0.1",
    port: int = 8787,
    executable: str | Path | None = None,
    name: str = APP_SHORTCUT_NAME,
    desktop: bool = True,
    start_menu: bool = True,
    dry_run: bool = False,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Create or dry-run per-user Windows shortcuts and return a machine-readable result."""
    if not desktop and not start_menu:
        raise ValueError("at least one shortcut location must be selected")
    plan = build_shortcut_plan(
        working_directory=working_directory,
        host=host,
        port=port,
        executable=executable,
        name=name,
    )
    planned_paths = _planned_windows_locations(name)
    selected_locations = [key for key, enabled in (("desktop", desktop), ("start_menu", start_menu)) if enabled]
    if dry_run:
        return {
            **plan,
            "ok": True,
            "dry_run": True,
            "shortcuts": [
                {"location": location, "path": planned_paths[location], "created": False}
                for location in selected_locations
            ],
        }
    if not is_windows():
        raise RuntimeError("Windows shortcut installation can only run on Windows; use --dry-run to inspect the plan")

    script = build_shortcut_powershell(plan, desktop=desktop, start_menu=start_menu)
    encoded = encode_powershell_command(script)
    completed = runner(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
        **subprocess_no_window_kwargs(),
    )
    if int(getattr(completed, "returncode", 1)) != 0:
        detail = str(getattr(completed, "stderr", "") or getattr(completed, "stdout", "")).strip()
        raise RuntimeError(f"PowerShell shortcut creation failed: {detail or 'unknown error'}")
    raw = str(getattr(completed, "stdout", "")).strip()
    try:
        parsed = json.loads(raw) if raw else []
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"PowerShell shortcut creation returned invalid JSON: {raw[:300]}") from exc
    if isinstance(parsed, dict):
        parsed = [parsed]
    return {
        **plan,
        "ok": True,
        "dry_run": False,
        "shortcuts": parsed,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Install per-user BDF Studio Windows shortcuts")
    parser.add_argument("--host", default=env_get("BDF_STUDIO_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(env_get("BDF_STUDIO_PORT", "8787")))
    parser.add_argument("--working-directory", default=os.getcwd())
    parser.add_argument("--name", default=APP_SHORTCUT_NAME)
    parser.add_argument("--desktop", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--start-menu", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--dry-run", action="store_true", help="print the planned shortcuts without requiring Windows")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = install_desktop_shortcuts(
            working_directory=args.working_directory,
            host=args.host,
            port=args.port,
            name=args.name,
            desktop=args.desktop,
            start_menu=args.start_menu,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"[BDF Studio] Shortcut installation failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
