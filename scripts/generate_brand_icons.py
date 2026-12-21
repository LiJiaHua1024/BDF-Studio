"""Generate full BDF Studio multi-platform icon suite (Web, Python desktop, Tauri v2)."""
from __future__ import annotations

import argparse
import io
import shutil
import struct
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_PNG = REPO_ROOT / "bdf_studio" / "resources" / "icons" / "bdf-studio-icon.png"
DEFAULT_SOURCE_SVG = REPO_ROOT / "bdf_studio" / "resources" / "icons" / "bdf-studio-icon.svg"
DEFAULT_SOURCE_ICO = REPO_ROOT / "bdf_studio" / "resources" / "icons" / "bdf-studio-icon.ico"

TAURI_PNG_SIZES: dict[str, int] = {
    "32x32.png": 32,
    "128x128.png": 128,
    "128x128@2x.png": 256,
    "icon.png": 512,
    "Square30x30Logo.png": 30,
    "Square44x44Logo.png": 44,
    "Square71x71Logo.png": 71,
    "Square89x89Logo.png": 89,
    "Square107x107Logo.png": 107,
    "Square142x142Logo.png": 142,
    "Square150x150Logo.png": 150,
    "Square284x284Logo.png": 284,
    "Square310x310Logo.png": 310,
    "StoreLogo.png": 50,
}

ICNS_CHUNKS: tuple[tuple[bytes, int], ...] = (
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic09", 512),
    (b"ic10", 1024),
)


def _resized_png_bytes(img: Image.Image, size: int) -> bytes:
    resized = img.resize((size, size), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    resized.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def write_icns(img: Image.Image, target: Path) -> None:
    """Write a valid macOS .icns container with PNG-compressed icon chunks."""
    chunks: list[bytes] = []
    for ostype, size in ICNS_CHUNKS:
        png = _resized_png_bytes(img, size)
        chunks.append(ostype + struct.pack(">I", 8 + len(png)) + png)
    body = b"".join(chunks)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"icns" + struct.pack(">I", 8 + len(body)) + body)


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _load_ico_frames(ico_path: Path) -> dict[int, Image.Image]:
    """Extract all square RGBA frames from a multi-size .ico container."""
    frames: dict[int, Image.Image] = {}
    with Image.open(ico_path) as ico:
        for w, h in sorted(ico.info.get("sizes") or ()):
            if w != h:
                continue
            ico.size = (w, h)
            ico.load()
            frames[w] = ico.convert("RGBA").copy()
    return frames


def _copy_if_distinct(src: Path, dst: Path) -> None:
    if src.resolve() != dst.resolve():
        shutil.copyfile(src, dst)


def generate_icons(
    source_png: Path,
    source_svg: Path | None = None,
    source_ico: Path | None = None,
    regenerate_ico: bool = False,
) -> list[Path]:
    """Generate SVG, PNG, multi-size ICO, and ICNS assets across frontend, Python, and Tauri."""
    if not source_png.is_file():
        raise FileNotFoundError(f"Source PNG icon not found: {source_png}")

    written: list[Path] = []
    public_dir = REPO_ROOT / "frontend" / "public"
    res_icons_dir = REPO_ROOT / "bdf_studio" / "resources" / "icons"
    tauri_icons_dir = REPO_ROOT / "src-tauri" / "icons"
    for directory in (public_dir, res_icons_dir, tauri_icons_dir):
        directory.mkdir(parents=True, exist_ok=True)

    if source_svg is not None and source_svg.is_file():
        for dst in (public_dir / "favicon.svg", public_dir / "bdf-studio-icon.svg"):
            _copy_if_distinct(source_svg, dst)
            written.append(dst)

    ico_targets = (
        tauri_icons_dir / "icon.ico",
        res_icons_dir / "bdf-studio-icon.ico",
        public_dir / "favicon.ico",
    )
    use_curated_ico = source_ico is not None and source_ico.is_file() and not regenerate_ico
    ico_frames: dict[int, Image.Image] = {}
    if use_curated_ico and source_ico is not None:
        ico_frames = _load_ico_frames(source_ico)
        for ico_dst in ico_targets:
            _copy_if_distinct(source_ico, ico_dst)
            written.append(ico_dst)

    with Image.open(source_png) as raw:
        master = raw.convert("RGBA")

        for filename, size in TAURI_PNG_SIZES.items():
            dst = tauri_icons_dir / filename
            if size in ico_frames:
                dst.write_bytes(_png_bytes(ico_frames[size]))
            elif size <= 48 and ico_frames:
                candidates = [frame_size for frame_size in sorted(ico_frames) if frame_size >= size]
                src_frame = ico_frames[candidates[0]] if candidates else master
                dst.write_bytes(_resized_png_bytes(src_frame, size))
            else:
                dst.write_bytes(_resized_png_bytes(master, size))
            written.append(dst)

        for dst, size in (
            (public_dir / "bdf-studio-icon-256.png", 256),
            (res_icons_dir / "bdf-studio-icon.png", 256),
        ):
            dst.write_bytes(_resized_png_bytes(master, size))
            written.append(dst)

        if not use_curated_ico:
            ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
            for ico_dst in ico_targets:
                master.save(ico_dst, format="ICO", sizes=ico_sizes)
                written.append(ico_dst)

        icns_dst = tauri_icons_dir / "icon.icns"
        write_icns(master, icns_dst)
        written.append(icns_dst)

    return written


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate BDF Studio brand icons for Web, Python, and Tauri v2.")
    parser.add_argument("--source-png", type=Path, default=DEFAULT_SOURCE_PNG)
    parser.add_argument("--source-svg", type=Path, default=DEFAULT_SOURCE_SVG)
    parser.add_argument("--source-ico", type=Path, default=DEFAULT_SOURCE_ICO)
    parser.add_argument(
        "--regenerate-ico",
        action="store_true",
        help="Regenerate .ico layers from --source-png instead of preserving --source-ico.",
    )
    args = parser.parse_args()
    written = generate_icons(
        args.source_png,
        args.source_svg,
        source_ico=args.source_ico,
        regenerate_ico=args.regenerate_ico,
    )
    print(f"Generated {len(written)} brand icon assets.")
    for path in written:
        print(f" - {path.relative_to(REPO_ROOT)} ({path.stat().st_size} B)")


if __name__ == "__main__":
    main()
