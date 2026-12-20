"""
Lumina — BMP carver plugin.

Windows bitmaps (very common on 1995-2005 PCs: scans, Paint drawings,
wallpapers) start with a 14-byte file header::

    "BM"  u32 LE file size  u32 reserved (0)  u32 LE pixel-data offset

followed by a DIB header whose size identifies the version (12 = OS/2,
40 = BITMAPINFOHEADER, 52/56/64/108/124 = later versions).

For uncompressed bitmaps the exact size is recomputed from width, height
and bit depth, and cross-checked against the declared file size. Many
writers set the declared size to 0; the computed size is used then.
"""

from __future__ import annotations

import struct

from .base_plugin import BaseCarverPlugin, Measurement

_DIB_SIZES = frozenset({12, 40, 52, 56, 64, 108, 124})
_BPP = frozenset({1, 4, 8, 16, 24, 32})
_MAX_BMP = 512 * 1024 * 1024


def _parse(b: bytes) -> tuple[int, int, int, int, int, int, int] | None:
    """Return (declared, pix_off, dib, width, height, bpp, compression) or None."""
    if len(b) < 26 or b[:2] != b"BM" or b[6:10] != b"\x00\x00\x00\x00":
        return None
    declared, _, pix_off, dib = struct.unpack_from("<IIII", b, 2)
    if dib not in _DIB_SIZES or pix_off < 14 + dib or pix_off > 16384:
        return None
    if dib == 12:
        width, height, planes, bpp = struct.unpack_from("<HhHH", b, 18)
        compression = 0
    else:
        if len(b) < 34:
            return None
        width, height, planes, bpp, compression = struct.unpack_from("<iiHHI", b, 18)
    if planes != 1 or bpp not in _BPP or not 0 < width <= 65535:
        return None
    if height == 0 or abs(height) > 65535 or compression > 6:
        return None
    return declared, pix_off, dib, width, abs(height), bpp, compression


class BmpPlugin(BaseCarverPlugin):
    extension = ".bmp"
    category = "image"
    min_size = 26
    default_size_kb = 1024
    handled_extensions = (".bmp",)

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [(b"BM", None)]

    def validate_mime(self, file_bytes: bytes) -> bool:
        return _parse(file_bytes) is not None

    def measure(self, data, start, footer, read_at, abs_offset):
        parsed = _parse(data[start: start + 64])
        if parsed is None:
            return None
        declared, pix_off, _dib, width, height, bpp, compression = parsed
        row = ((width * bpp + 31) // 32) * 4
        computed = pix_off + row * height if compression in (0, 3, 6) else 0

        if computed:
            if computed > _MAX_BMP:
                return None
            # Declared size is often padded by a few bytes; trust it when close.
            if computed <= declared <= computed + 4096:
                return Measurement(declared, 100, False)
            return Measurement(computed, 100 if declared in (0, computed) else 75, False)
        # Compressed (RLE): only the declared size is available.
        if pix_off < declared <= _MAX_BMP:
            return Measurement(declared, 75, False)
        return None
