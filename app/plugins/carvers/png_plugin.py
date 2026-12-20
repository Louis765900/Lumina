"""
Lumina — PNG carver plugin.

A PNG is the 8-byte signature followed by chunks::

    u32 BE length   4-letter type   data   u32 BE CRC-32 (type + data)

and ends with the IEND chunk. The first chunk must be IHDR (13 bytes).

`measure()` walks the chunks through the source and checks every CRC, so the
size is exact and a fragmented file stops at its last intact chunk
(integrity 70). The legacy rule stopped at the first ``IEND`` bytes found in
the scan block.
"""

from __future__ import annotations

import struct
import zlib

from ._source_view import ReadAt, SourceView
from .base_plugin import REJECT, BaseCarverPlugin, Measurement

_SIG = b"\x89PNG\r\n\x1a\n"
_MAX_PNG = 256 * 1024 * 1024
_MAX_CHUNK = 64 * 1024 * 1024
_BIT_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}


def _ihdr_ok(b: bytes) -> bool:
    if len(b) < 29 or b[:8] != _SIG or b[8:16] != b"\x00\x00\x00\x0dIHDR":
        return False
    width, height, depth, color, comp, filt, inter = struct.unpack_from(">IIBBBBB", b, 16)
    return (
        0 < width <= 1_000_000
        and 0 < height <= 1_000_000
        and depth in _BIT_DEPTHS.get(color, ())
        and comp == 0
        and filt == 0
        and inter in (0, 1)
    )


def _is_type(t: bytes) -> bool:
    return len(t) == 4 and all(65 <= c <= 90 or 97 <= c <= 122 for c in t)


class PngPlugin(BaseCarverPlugin):
    extension = ".png"
    category = "image"
    min_size = 29
    default_size_kb = 1024
    handled_extensions = (".png",)

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [(_SIG, b"IEND\xaeB`\x82")]

    def validate_mime(self, file_bytes: bytes) -> bool:
        return _ihdr_ok(file_bytes)

    def measure(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
        read_at: ReadAt | None,
        abs_offset: int,
    ) -> Measurement | None:
        view = SourceView(data, start, read_at, abs_offset)
        if not _ihdr_ok(view.get(0, 29)):
            return REJECT
        pos = 8
        good_end = 8
        images = 0
        while pos < _MAX_PNG:
            hdr = view.get(pos, 8)
            if len(hdr) < 8:
                break
            length = struct.unpack_from(">I", hdr)[0]
            ctype = hdr[4:8]
            if length > _MAX_CHUNK or not _is_type(ctype):
                break
            body = view.get(pos + 4, length + 8)
            if len(body) < length + 8:
                break
            crc = struct.unpack_from(">I", body, length + 4)[0]
            if zlib.crc32(body[: length + 4]) != crc:
                break
            pos += 12 + length
            good_end = pos
            if ctype == b"IDAT":
                images += 1
            elif ctype == b"IEND":
                return Measurement(pos, 100, claims=True)
        if images == 0:
            return None
        return Measurement(good_end, 70, claims=False)
