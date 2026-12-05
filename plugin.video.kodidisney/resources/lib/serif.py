# -*- coding: utf-8 -*-
"""Draw display titles and progress arcs without a Kodi skin font.

Noto Serif Display is OFL and ships with this add-on. Kodi only loads fonts
named by the active skin, so titles are painted from that font's glyph atlas.
"""

import json
import math
import struct
import zlib
from pathlib import Path

_MEDIA = Path(__file__).resolve().parents[1] / "skins" / "Default" / "media"
_META = None
_PIXELS = None


def _chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def write_png(path, width, height, rgba):
    rows = []
    stride = width * 4
    for y in range(height):
        rows.append(b"\x00" + rgba[y * stride:(y + 1) * stride])
    png = b"\x89PNG\r\n\x1a\n"
    png += _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    png += _chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
    png += _chunk(b"IEND", b"")
    Path(path).write_bytes(png)


def _read_png(path):
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("atlas")
    offset = 8
    width = height = None
    compressed = []
    while offset < len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        tag = data[offset + 4:offset + 8]
        chunk = data[offset + 8:offset + 8 + length]
        offset += 12 + length
        if tag == b"IHDR":
            width, height = struct.unpack(">II", chunk[:8])
        elif tag == b"IDAT":
            compressed.append(chunk)
        elif tag == b"IEND":
            break
    raw = zlib.decompress(b"".join(compressed))
    stride = width * 4
    pixels = bytearray(height * stride)
    source = 0
    for y in range(height):
        filt = raw[source]
        source += 1
        row = raw[source:source + stride]
        source += stride
        if filt != 0:
            raise ValueError("atlas filter")
        pixels[y * stride:(y + 1) * stride] = row
    return width, height, bytes(pixels)


def _atlas():
    global _META, _PIXELS
    if _PIXELS is None:
        _META = json.loads((_MEDIA / "serif-glyphs.json").read_text(encoding="utf-8"))
        _width, _height, _PIXELS = _read_png(_MEDIA / "serif-atlas.png")
        if _width != _META["width"] or _height != _META["height"]:
            raise ValueError("atlas size")
    return _META, _PIXELS


def render_title(text, dest, width, height, size=78):
    """Paint ivory serif text into a transparent PNG. Returns the path or ''."""
    text = (text or "").strip()
    if not text or width < 8 or height < 8:
        return ""
    try:
        meta, pixels = _atlas()
    except (OSError, ValueError):
        return ""
    glyphs = meta["glyphs"]
    atlas_w = meta["width"]
    base = float(meta["size"])
    advances = []
    total = 0.0
    for ch in text:
        glyph = glyphs.get(ch) or glyphs.get(" ")
        if not glyph:
            continue
        advances.append((ch, glyph))
        total += glyph[4]
    if total <= 0:
        return ""
    scale = min(size / base, (width - 4) / (total * (size / base)))
    out_w = max(1, min(width, int(total * scale) + 4))
    out_h = height
    buf = bytearray(out_w * out_h * 4)
    pen = 2.0
    atlas_h = meta["height"]
    for ch, glyph in advances:
        gx, gy, gw, gh, advance = glyph
        dw = max(1, int(gw * scale))
        dh = max(1, int(gh * scale))
        top = max(0, (out_h - dh) // 2)
        for dy in range(dh):
            sy = min(atlas_h - 1, gy + int(dy / scale))
            oy = top + dy
            if oy >= out_h:
                break
            for dx in range(dw):
                sx = min(atlas_w - 1, gx + int(dx / scale))
                alpha = pixels[(sy * atlas_w + sx) * 4 + 3]
                if alpha < 8:
                    continue
                ox = int(pen) + dx
                if ox >= out_w:
                    continue
                index = (oy * out_w + ox) * 4
                buf[index:index + 4] = bytes((242, 237, 226, alpha))
        pen += advance * scale
    write_png(dest, out_w, out_h, bytes(buf))
    return dest


def write_arc(path, percent, size=640):
    """Coral progress arc, clockwise from the top. percent is 0-100."""
    percent = max(0.0, min(100.0, float(percent)))
    if percent <= 0:
        return ""
    sweep = 360.0 * percent / 100.0
    buf = bytearray(size * size * 4)
    cx = (size - 1) / 2.0
    radius = size / 2.0 - 14.0
    stroke = 12.0
    for y in range(size):
        for x in range(size):
            dx = x - cx
            dy = y - cx
            dist = math.hypot(dx, dy)
            if abs(dist - radius) > stroke / 2.0:
                continue
            angle = math.degrees(math.atan2(dy, dx))
            clockwise = (angle + 90.0) % 360.0
            if clockwise > sweep:
                continue
            index = (y * size + x) * 4
            buf[index:index + 4] = bytes((241, 96, 89, 255))
    write_png(path, size, size, bytes(buf))
    return path
