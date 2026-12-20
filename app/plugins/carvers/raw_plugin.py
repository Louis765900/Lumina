"""
RAW camera format plugin for FileCarver.

Handles formats with distinctive, non-TIFF headers:
  - ORF  (Olympus RAW): IIRO / MMOR prefix
  - RW2  (Panasonic RAW): IIU\x00 prefix
  - RAF  (Fujifilm RAW): FUJIFILMCCD-RAW prefix (16 bytes)

These headers do not collide with generic TIFF (.tiff / .arw / .nef) so
no MIME-level disambiguation is needed — the header match alone is
conclusive.

Sizes are exact: ORF and RW2 are TIFF structures with their own magic and
are walked like a TIFF; a RAF header lists the offset and length of its
JPEG preview, CFA header and raw data. A header that does not hold up is
rejected (the 4-byte magics otherwise match random data now and then).
"""

from __future__ import annotations

import struct

from app.plugins.carvers._source_view import ReadAt, SourceView
from app.plugins.carvers.base_plugin import REJECT, BaseCarverPlugin, Measurement
from app.plugins.carvers.tiff_plugin import RAW_MAGICS, walk_tiff

_MAX_RAW = 1024 * 1024 * 1024

# Minimum plausible RAW file (manufacturer thumbnails are at least 512 KB)
_MIN_RAW_KB = 512
_DEFAULT_KB  = 16_384   # 16 MB default — typical mid-range camera RAW


class RawPhotoPlugin(BaseCarverPlugin):
    """Carver for ORF, RW2, and RAF raw camera formats."""

    extension           = ".orf"
    category            = "image"
    min_size            = _MIN_RAW_KB * 1024
    default_size_kb     = _DEFAULT_KB
    handled_extensions  = (".orf", ".rw2", ".raf")

    # Maps the first N bytes of each signature to its extension.
    _MAGIC: dict[bytes, str] = {
        b"IIRO":             ".orf",   # Olympus LE
        b"MMOR":             ".orf",   # Olympus BE
        b"IIU\x00":         ".rw2",   # Panasonic RW2
        b"FUJIFILMCCD-RAW": ".raf",   # Fujifilm RAF
    }

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [
            (b"IIRO",             None),
            (b"MMOR",             None),
            (b"IIU\x00",         None),
            (b"FUJIFILMCCD-RAW", None),
        ]

    def validate_mime(self, file_bytes: bytes) -> bool:
        return any(file_bytes[:len(magic)] == magic for magic in self._MAGIC)

    def refine_extension(self, data: bytes, idx: int) -> str:
        for magic, ext in self._MAGIC.items():
            n = len(magic)
            if data[idx: idx + n] == magic:
                return ext
        return self.extension

    def estimate_size(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
    ) -> tuple[int, int]:
        # RAW formats have no reliable in-buffer EOF marker.
        return self.default_size_kb, 75

    def measure(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
        read_at: ReadAt | None,
        abs_offset: int,
    ) -> Measurement | None:
        view = SourceView(data, start, read_at, abs_offset)
        ext = self.refine_extension(data, start)
        if ext == ".raf":
            size = _raf_size(view)
        else:
            walked = walk_tiff(view, RAW_MAGICS)
            size = walked[0] if walked else None
        if size is None:
            return REJECT
        if not view.get(size - 1, 1):
            return Measurement(size, 60, claims=False, ext=ext)
        return Measurement(size, 100, claims=True, ext=ext)


def _raf_size(view: SourceView) -> int | None:
    head = view.get(0, 108)
    if len(head) < 108 or head[:16] != b"FUJIFILMCCD-RAW ":
        return None
    jpeg_off, jpeg_len, hdr_off, hdr_len, cfa_off, cfa_len = struct.unpack_from(">6I", head, 84)
    if not jpeg_len or view.get(jpeg_off, 2) != b"\xff\xd8":
        return None
    end = 0
    for off, length in ((jpeg_off, jpeg_len), (hdr_off, hdr_len), (cfa_off, cfa_len)):
        if off + length > _MAX_RAW:
            return None
        if length:
            end = max(end, off + length)
    return end or None
