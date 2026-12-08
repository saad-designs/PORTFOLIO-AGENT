"""Generate icon-192.png and icon-512.png (standard library only).

Run: python pm/web/make_icons.py
A dark rounded-free square with a light rising bar chart mark.
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

BG = (15, 20, 25)
FG = (230, 237, 243)
ACCENT = (63, 185, 120)


def png(size: int, pixel) -> bytes:
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            rows.extend(pixel(x / size, y / size))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


def pixel(u: float, v: float):
    # three rising bars inside the safe zone (maskable icons keep ~10% margin)
    bars = [(0.24, 0.38, 0.62), (0.44, 0.56, 0.45), (0.64, 0.76, 0.28)]
    for i, (x0, x1, top) in enumerate(bars):
        if x0 <= u <= x1 and top <= v <= 0.74:
            return ACCENT if i == 2 else FG
    if 0.20 <= u <= 0.80 and 0.76 <= v <= 0.79:
        return FG
    return BG


if __name__ == "__main__":
    out = Path(__file__).resolve().parent
    for s in (192, 512):
        (out / f"icon-{s}.png").write_bytes(png(s, pixel))
        print("wrote", out / f"icon-{s}.png")
