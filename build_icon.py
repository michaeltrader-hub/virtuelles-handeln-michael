"""Generate Smartbroker+-inspired 64x64 RGBA PNG and PNG-in-ICO app icons using pure Python stdlib."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "assets"
PNG_PATH = OUT_DIR / "smartpaper.png"
ICO_PATH = OUT_DIR / "smartpaper.ico"


def _dist_to_segment(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _rounded_rect_sdf(px: float, py: float, size: float, radius: float) -> float:
    half = size / 2.0 - 1.5
    cx, cy = size / 2.0, size / 2.0
    qx = abs(px - cx) - (half - radius)
    qy = abs(py - cy) - (half - radius)
    outside = math.hypot(max(qx, 0.0), max(qy, 0.0))
    inside = min(max(qx, qy), 0.0)
    return outside + inside - radius


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _encode_png(width: int, height: int, rgba: bytes) -> bytes:
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)  # filter type 0
        raw.extend(rgba[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), level=9))
        + _png_chunk(b"IEND", b"")
    )


def _render_icon(size: int = 64) -> bytes:
    rgba = bytearray(size * size * 4)

    # Sparkline / upward chart segments
    segments = [
        (13.0, 46.0, 25.0, 35.0),
        (25.0, 35.0, 33.0, 41.0),
        (33.0, 41.0, 46.0, 24.0),
        # Arrow head
        (46.0, 24.0, 38.5, 25.0),
        (46.0, 24.0, 45.0, 31.5),
    ]
    # Crisp '+' mark in top-right corner
    plus_segs = [
        (48.0, 11.0, 48.0, 21.0),
        (43.0, 16.0, 53.0, 16.0),
    ]

    for y in range(size):
        for x in range(size):
            px, py = x + 0.5, y + 0.5
            sdf = _rounded_rect_sdf(px, py, size, radius=14.0)
            if sdf >= 1.0:
                continue
            alpha = max(0.0, min(1.0, 1.0 - sdf)) if sdf > 0.0 else 1.0

            # Gradient #0066FF -> #0044CC (diagonal top-left to bottom-right)
            t = max(0.0, min(1.0, (x + y) / (2.0 * (size - 1))))
            r = 0.0 + (0.0 - 0.0) * t
            g = 112.0 + (62.0 - 112.0) * t
            b = 255.0 + (204.0 - 255.0) * t

            # Subtle inner highlight on top edge
            if py < 24.0:
                gloss = max(0.0, (24.0 - py) / 24.0) * 0.14
                r = r * (1.0 - gloss) + 255.0 * gloss
                g = g * (1.0 - gloss) + 255.0 * gloss
                b = b * (1.0 - gloss) + 255.0 * gloss

            # Subtle horizontal baseline under chart
            base_d = _dist_to_segment(px, py, 13.0, 50.0, 51.0, 50.0)
            if base_d < 1.3:
                w = max(0.0, min(1.0, 1.3 - base_d)) * 0.35
                r = r * (1.0 - w) + 255.0 * w
                g = g * (1.0 - w) + 255.0 * w
                b = b * (1.0 - w) + 255.0 * w

            # White sparkline + arrow
            min_chart_d = min(_dist_to_segment(px, py, *seg) for seg in segments)
            if min_chart_d < 2.9:
                w = max(0.0, min(1.0, (2.9 - min_chart_d) / 1.1))
                r = r * (1.0 - w) + 255.0 * w
                g = g * (1.0 - w) + 255.0 * w
                b = b * (1.0 - w) + 255.0 * w

            # White '+' mark in top-right corner
            min_plus_d = min(_dist_to_segment(px, py, *seg) for seg in plus_segs)
            if min_plus_d < 2.1:
                w = max(0.0, min(1.0, (2.1 - min_plus_d) / 0.9))
                r = r * (1.0 - w) + 255.0 * w
                g = g * (1.0 - w) + 255.0 * w
                b = b * (1.0 - w) + 255.0 * w

            idx = (y * size + x) * 4
            rgba[idx] = int(round(max(0.0, min(255.0, r))))
            rgba[idx + 1] = int(round(max(0.0, min(255.0, g))))
            rgba[idx + 2] = int(round(max(0.0, min(255.0, b))))
            rgba[idx + 3] = int(round(alpha * 255.0))

    return bytes(rgba)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    size = 64
    rgba = _render_icon(size)
    png_bytes = _encode_png(size, size, rgba)
    PNG_PATH.write_bytes(png_bytes)

    # Valid Windows ICO header + 1 directory entry wrapping PNG payload (supported since Windows Vista)
    ico_header = struct.pack("<HHH", 0, 1, 1)  # reserved=0, type=1 (ICO), count=1
    ico_entry = struct.pack(
        "<BBBBHHII",
        size,          # width
        size,          # height
        0,             # color count
        0,             # reserved
        1,             # color planes
        32,            # bits per pixel
        len(png_bytes),
        6 + 16,        # offset to PNG bytes
    )
    ICO_PATH.write_bytes(ico_header + ico_entry + png_bytes)
    print(f"Created {PNG_PATH} ({len(png_bytes)} bytes) and {ICO_PATH} ({len(ico_header + ico_entry + png_bytes)} bytes)")


if __name__ == "__main__":
    main()
