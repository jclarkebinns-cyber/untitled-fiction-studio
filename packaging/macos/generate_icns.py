#!/usr/bin/env python3
"""Generates macOS AppIcon.icns (and updates static/icon.png when Pillow is installed).

Works with zero external dependencies by wrapping the pre-masked 1024x1024 PNG into an `ic10`
ICNS container when Pillow is absent, and generates the full multi-resolution Retina ICNS table
when Pillow is available.
"""

from __future__ import annotations

import io
from pathlib import Path
import struct
import sys

try:
    from PIL import Image, ImageChops, ImageDraw
except ImportError:  # pragma: no cover - stdlib fallback
    Image = None  # type: ignore[assignment]
    ImageChops = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]


SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent.parent
CANONICAL_SOURCE = SCRIPT_DIR / "app_icon_source.png"


def _create_squircle_mask(size: int):
    scale = 4
    big = size * scale
    mask = Image.new("L", (big, big), 0)
    draw = ImageDraw.Draw(mask)
    radius = int(big * 0.225)
    draw.rounded_rectangle((0, 0, big - 1, big - 1), radius=radius, fill=255)
    return mask.resize((size, size), Image.Resampling.LANCZOS)


def _encode_png(img, target_size: int) -> bytes:
    resized = img if img.size == (target_size, target_size) else img.resize(
        (target_size, target_size), Image.Resampling.LANCZOS
    )
    buf = io.BytesIO()
    resized.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _pack_icns(entries: list[tuple[bytes, bytes]]) -> bytes:
    body = bytearray()
    for ostype, png_bytes in entries:
        body.extend(ostype)
        body.extend(struct.pack(">I", 8 + len(png_bytes)))
        body.extend(png_bytes)
    return b"icns" + struct.pack(">I", 8 + len(body)) + bytes(body)


def build_icns(output_path: Path) -> None:
    if not CANONICAL_SOURCE.is_file():
        raise FileNotFoundError(f"Could not locate {CANONICAL_SOURCE}")

    if Image is None:
        # Pure-stdlib fallback: wrap the pre-masked 1024x1024 source PNG in an ic10 Retina ICNS chunk.
        raw_png = CANONICAL_SOURCE.read_bytes()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(_pack_icns([(b"ic10", raw_png)]))
        return

    img = Image.open(CANONICAL_SOURCE).convert("RGBA")
    if img.size != (1024, 1024):
        img = img.resize((1024, 1024), Image.Resampling.LANCZOS)
    mask = _create_squircle_mask(1024)
    r, g, b, a = img.split()
    img.putalpha(ImageChops.multiply(a, mask))

    static_icon = ROOT_DIR / "studio_harness" / "static" / "icon.png"
    static_icon.parent.mkdir(parents=True, exist_ok=True)
    img.resize((192, 192), Image.Resampling.LANCZOS).save(static_icon, format="PNG", optimize=True)

    entries = [
        (b"icp4", _encode_png(img, 16)),
        (b"icp5", _encode_png(img, 32)),
        (b"ic11", _encode_png(img, 32)),
        (b"icp6", _encode_png(img, 64)),
        (b"ic12", _encode_png(img, 64)),
        (b"ic07", _encode_png(img, 128)),
        (b"ic08", _encode_png(img, 256)),
        (b"ic13", _encode_png(img, 256)),
        (b"ic09", _encode_png(img, 512)),
        (b"ic14", _encode_png(img, 512)),
        (b"ic10", _encode_png(img, 1024)),
    ]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(_pack_icns(entries))


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("AppIcon.icns")
    build_icns(out)
