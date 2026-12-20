"""
Lumina — TIFF and TIFF-based camera RAW carver plugin (.tiff, .cr2, .nef,
.arw, .dng, .orf, .pef).

A TIFF has no end marker: it is an 8-byte header (byte order "II"/"MM",
42, offset of the first IFD) and a graph of IFDs (directories of 12-byte
entries) pointing at the image data. The file ends at the furthest byte
any entry refers to: the IFDs themselves, values longer than 4 bytes, image
strips and tiles, the JPEG thumbnail, and the EXIF / GPS / sub-IFDs. Walking
that graph gives the exact size.

The IFD checks (entry count, field types, ascending tags) rule out the
4-byte header appearing by chance, which used to report an 8 MB "TIFF"
inside every camera JPEG's EXIF block. The file is claimed, so the JPEG
previews inside RAW files are not reported separately.

The extension comes from the camera make (Canon CR2 header, NIKON, SONY…)
or the DNGVersion tag.
"""

from __future__ import annotations

import struct

from ._source_view import ReadAt, SourceView
from .base_plugin import REJECT, BaseCarverPlugin, Measurement

_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}
_MAX_TIFF = 1024 * 1024 * 1024
_MAX_IFDS = 64
_MAX_ENTRIES = 1000
_MAX_VALUES = 1 << 20

_SUB_IFD_TAGS = (330, 34665, 34853, 40965)  # SubIFDs, Exif, GPS, Interoperability
_PAIRS = ((273, 279), (324, 325), (513, 514))  # strips, tiles, JPEG thumbnail
_MAKE, _DNG_VERSION = 271, 50706
_MAKE_EXT = (
    (b"NIKON", ".nef"),
    (b"SONY", ".arw"),
    (b"OLYMPUS", ".orf"),
    (b"PENTAX", ".pef"),
    (b"Canon", ".cr2"),
)


class _Tiff:
    def __init__(self, view: SourceView, little: bool) -> None:
        self.view = view
        self.e = "<" if little else ">"

    def u16(self, b: bytes, at: int) -> int:
        return int(struct.unpack_from(self.e + "H", b, at)[0])

    def u32(self, b: bytes, at: int) -> int:
        return int(struct.unpack_from(self.e + "I", b, at)[0])

    def values(self, entry: bytes) -> list[int]:
        """Integer values of a SHORT/LONG entry (inline or at its offset)."""
        typ, count = self.u16(entry, 2), self.u32(entry, 4)
        size = _TYPE_SIZE.get(typ, 0)
        if typ not in (3, 4, 13) or not 0 < count <= _MAX_VALUES:
            return []
        raw = entry[8:12] if size * count <= 4 else self.view.get(self.u32(entry, 8), size * count)
        if len(raw) < size * count:
            return []
        code = "H" if size == 2 else "I"
        return list(struct.unpack_from(f"{self.e}{count}{code}", raw))


def _ifd_ok(t: _Tiff, ifd: bytes, n: int) -> bool:
    last = -1
    for i in range(min(n, 16)):
        tag, typ = t.u16(ifd, 2 + 12 * i), t.u16(ifd, 4 + 12 * i)
        if typ not in _TYPE_SIZE or tag < last:
            return False
        last = tag
    return True


_MAGICS = (b"II*\x00", b"MM\x00*")
RAW_MAGICS = (b"IIRO", b"MMOR", b"IIU\x00")  # Olympus ORF, Panasonic RW2


def walk_tiff(view: SourceView, magics: tuple[bytes, ...] = _MAGICS) -> tuple[int, str] | None:
    """Return (size_bytes, extension) of a TIFF at relative offset 0."""
    head = view.get(0, 16)
    if len(head) < 8 or head[:4] not in magics:
        return None
    t = _Tiff(view, head[0] == 0x49)
    first = t.u32(head, 4)
    if not 8 <= first < _MAX_TIFF:
        return None

    end = 8
    ext = ".tiff"
    queue, seen = [first], set()
    while queue and len(seen) < _MAX_IFDS:
        off = queue.pop(0)
        if off in seen or not 8 <= off < _MAX_TIFF:
            continue
        seen.add(off)
        count_raw = view.get(off, 2)
        if len(count_raw) < 2:
            return None
        n = t.u16(count_raw, 0)
        if not 1 <= n <= _MAX_ENTRIES:
            if off == first:
                return None
            continue
        ifd = view.get(off, 2 + 12 * n + 4)
        if len(ifd) < 2 + 12 * n + 4 or not _ifd_ok(t, ifd, n):
            if off == first:
                return None
            continue
        end = max(end, off + 2 + 12 * n + 4)
        entries = {}
        for i in range(n):
            entry = ifd[2 + 12 * i : 14 + 12 * i]
            tag, typ, count = t.u16(entry, 0), t.u16(entry, 2), t.u32(entry, 4)
            entries[tag] = entry
            size = _TYPE_SIZE.get(typ, 0) * count
            if size > 4:
                at = t.u32(entry, 8)
                if at + size > _MAX_TIFF:
                    return None
                end = max(end, at + size)
            if tag in _SUB_IFD_TAGS:
                queue.extend(t.values(entry))
        for off_tag, len_tag in _PAIRS:
            if off_tag in entries and len_tag in entries:
                for at, length in zip(
                    t.values(entries[off_tag]), t.values(entries[len_tag]), strict=False
                ):
                    if at + length > _MAX_TIFF:
                        return None
                    end = max(end, at + length)
        if off == first:
            ext = _extension(t, head, entries)
        nxt = t.u32(ifd, 2 + 12 * n)
        if nxt:
            queue.append(nxt)
    return end, ext


def _extension(t: _Tiff, head: bytes, entries: dict[int, bytes]) -> str:
    if _DNG_VERSION in entries:
        return ".dng"
    make = b""
    if _MAKE in entries:
        entry = entries[_MAKE]
        count = t.u32(entry, 4)
        make = entry[8 : 8 + count] if count <= 4 else t.view.get(t.u32(entry, 8), min(count, 64))
    for prefix, ext in _MAKE_EXT:
        if make.startswith(prefix):
            if ext == ".cr2" and head[8:10] != b"CR":
                return ".tiff"
            return ext
    return ".tiff"


class TiffPlugin(BaseCarverPlugin):
    extension = ".tiff"
    category = "image"
    min_size = 8
    default_size_kb = 8192
    handled_extensions = (".tiff", ".cr2", ".nef", ".arw", ".dng", ".orf", ".pef")

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [(b"II*\x00", None), (b"MM\x00*", None)]

    def validate_mime(self, file_bytes: bytes) -> bool:
        if len(file_bytes) < 8:
            return False
        little = file_bytes[0] == 0x49
        first = struct.unpack_from("<I" if little else ">I", file_bytes, 4)[0]
        return 8 <= first < _MAX_TIFF

    def measure(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
        read_at: ReadAt | None,
        abs_offset: int,
    ) -> Measurement | None:
        view = SourceView(data, start, read_at, abs_offset)
        walked = walk_tiff(view)
        if walked is None:
            return REJECT
        size, ext = walked
        if not view.get(size - 1, 1):
            return Measurement(size, 60, claims=False, ext=ext)
        return Measurement(size, 100, claims=True, ext=ext)
