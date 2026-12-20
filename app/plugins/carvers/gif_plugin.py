"""
Lumina — GIF carver plugin.

Layout (GIF87a / GIF89a)::

    "GIF8?a"  logical screen descriptor (7)  [global colour table]
    { 0x21 extension: label + sub-blocks
    | 0x2C image: descriptor (9) [local colour table] LZW size + sub-blocks }*
    0x3B trailer

Sub-blocks are a length byte followed by that many bytes, ending with a 0.
The walk gives the exact size. The legacy rule ended a GIF at the first
0x3B byte, which nearly always sits inside the image data.
"""

from __future__ import annotations

from ._source_view import ReadAt, SourceView
from .base_plugin import REJECT, BaseCarverPlugin, Measurement

_MAX_GIF = 64 * 1024 * 1024


def _screen_ok(b: bytes) -> bool:
    if len(b) < 13 or b[:6] not in (b"GIF87a", b"GIF89a"):
        return False
    width = b[6] | (b[7] << 8)
    height = b[8] | (b[9] << 8)
    return 0 < width <= 16384 and 0 < height <= 16384


def _skip_sub_blocks(view: SourceView, pos: int) -> int:
    """Return the offset after the terminating 0 block, or -1."""
    while pos < _MAX_GIF:
        chunk = view.get(pos, 4096)
        if not chunk:
            return -1
        i = 0
        n = len(chunk)
        while i < n:
            size = chunk[i]
            if size == 0:
                return pos + i + 1
            i += 1 + size
        pos += i
    return -1


def walk_gif(view: SourceView) -> tuple[int, int] | None:
    head = view.get(0, 13)
    if not _screen_ok(head):
        return None
    flags = head[10]
    pos = 13 + (3 << ((flags & 7) + 1) if flags & 0x80 else 0)
    images = 0
    good_end = pos
    while pos < _MAX_GIF:
        b = view.get(pos, 10)
        if not b:
            break
        kind = b[0]
        if kind == 0x3B:
            return pos + 1, 100
        if kind == 0x21 and len(b) >= 2:
            nxt = _skip_sub_blocks(view, pos + 2)
        elif kind == 0x2C and len(b) == 10:
            lflags = b[9]
            p = pos + 10 + (3 << ((lflags & 7) + 1) if lflags & 0x80 else 0)
            lzw = view.get(p, 1)
            if not lzw or not 2 <= lzw[0] <= 12:
                break
            nxt = _skip_sub_blocks(view, p + 1)
            if nxt > 0:
                images += 1
        else:
            break
        if nxt < 0:
            break
        pos = good_end = nxt
    if images == 0:
        return None
    return good_end, 70


class GifPlugin(BaseCarverPlugin):
    extension = ".gif"
    category = "image"
    min_size = 13
    default_size_kb = 64
    handled_extensions = (".gif",)

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [(b"GIF87a", None), (b"GIF89a", None)]

    def validate_mime(self, file_bytes: bytes) -> bool:
        return _screen_ok(file_bytes)

    def measure(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
        read_at: ReadAt | None,
        abs_offset: int,
    ) -> Measurement | None:
        walked = walk_gif(SourceView(data, start, read_at, abs_offset))
        if walked is None:
            return REJECT
        size, integrity = walked
        return Measurement(size, integrity, claims=integrity == 100)
