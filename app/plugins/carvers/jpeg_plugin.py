"""
Lumina v2.0 — JPEG carver plugin.

Detects all JFIF / Exif / raw DCT variants and validates candidates via
standard JPEG marker inspection (SOI + 0xFF marker byte + known app/frame
segments within the first 256 B).

Size: the ISO/IEC 10918-1 segment structure is walked from SOI to EOI.
Length-prefixed segments are skipped whole, so the EXIF block of a camera
photo — which holds a complete thumbnail JPEG with its own FF D9 — never ends
the photo early. Entropy-coded data is searched for the next real marker
(FF followed by anything but 00, FF or RSTn) with one regex call per window.

`measure()` walks through the source (photos are often larger than the
scan block) and claims a complete photo, so the EXIF thumbnail and the TIFF
header inside the EXIF block are not reported as separate files. A photo
cut short (integrity 70) is not claimed: its walk may have run a few hundred
bytes into whatever file follows.
`estimate_size()` does the same walk on the in-memory block only.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from ._source_view import ReadAt, SourceView
from .base_plugin import REJECT, BaseCarverPlugin, Measurement

# Integrity scoring for fragmented reassembly (see estimate_size)
_FRAGMENT_MIN_SIZE = 2048  # bytes — below this, naive footer is suspect

# A real marker inside entropy-coded data: FF then anything but stuffing (00),
# fill (FF) or a restart marker (D0-D7).
_SCAN_MARKER = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")
_SCAN_WINDOW = 1024 * 1024
_MAX_JPEG = 128 * 1024 * 1024

Getter = Callable[[int, int], bytes]


def walk_jpeg(get: Getter, limit: int = _MAX_JPEG) -> tuple[int, int] | None:
    """
    Walk a JPEG from its SOI at relative offset 0.

    Returns ``(size_bytes, integrity)``: integrity 100 when EOI is reached,
    70 when the structure breaks after at least one scan (truncated or
    fragmented file; the size stops at the last good marker). Returns None
    when it breaks before any scan (headers unreadable).
    """
    p = 2
    last_valid_end: int | None = None
    while p < limit:
        hdr = get(p, 4)
        if len(hdr) < 2 or hdr[0] != 0xFF:
            break
        if hdr[1] == 0xFF:  # fill byte
            p += 1
            continue
        marker = hdr[1]
        if marker == 0xD9:
            return p + 2, 100
        if marker in (0x00, 0x01) or 0xD0 <= marker <= 0xD7:
            p += 2  # stuffing / TEM / stray RST: no payload
            continue
        if marker == 0xD8 or marker < 0xC0 or len(hdr) < 4:
            break
        seg_len = (hdr[2] << 8) | hdr[3]
        if seg_len < 2:
            break
        p += 2 + seg_len
        if marker != 0xDA:
            continue
        # Entropy-coded data until the next real marker.
        while p < limit:
            chunk = get(p, _SCAN_WINDOW + 1)
            m = _SCAN_MARKER.search(chunk)
            if m is not None:
                p += m.start()
                last_valid_end = p
                break
            if len(chunk) <= _SCAN_WINDOW:
                return (last_valid_end, 70) if last_valid_end else None
            p += _SCAN_WINDOW
        else:
            break
    if last_valid_end:
        return last_valid_end, 70
    return None


class JpegPlugin(BaseCarverPlugin):
    extension          = ".jpg"
    category           = "image"
    min_size           = 128
    default_size_kb    = 2048
    handled_extensions = (".jpg", ".jpeg")

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [
            (b"\xFF\xD8\xFF\xE0", b"\xFF\xD9"),   # JFIF
            (b"\xFF\xD8\xFF\xE1", b"\xFF\xD9"),   # Exif
            (b"\xFF\xD8\xFF\xDB", b"\xFF\xD9"),   # DQT / raw
            (b"\xFF\xD8\xFF\xC0", b"\xFF\xD9"),   # Baseline DCT
            (b"\xFF\xD8\xFF\xC2", b"\xFF\xD9"),   # Progressive DCT
            (b"\xFF\xD8\xFF\xC4", b"\xFF\xD9"),   # Huffman table
            (b"\xFF\xD8\xFF\xE2", b"\xFF\xD9"),   # ICC profile
            (b"\xFF\xD8\xFF\xE8", b"\xFF\xD9"),   # SPIFF
            (b"\xFF\xD8\xFF\xEE", b"\xFF\xD9"),   # Adobe
            (b"\xFF\xD8\xFF\xFE", b"\xFF\xD9"),   # Comment
        ]

    def validate_mime(self, file_bytes: bytes) -> bool:
        if len(file_bytes) < 4:
            return False

        # Must begin with SOI (FF D8) followed by a marker (FF XX)
        if file_bytes[0] != 0xFF or file_bytes[1] != 0xD8 or file_bytes[2] != 0xFF:
            return False

        marker = file_bytes[3]
        # Valid JPEG markers span 0xC0-0xFE (excluding 0xFF repeat and 0x00 stuffing)
        if not (0xC0 <= marker <= 0xFE):
            return False

        head = file_bytes[:64]
        # Fast path: well-known ASCII magic for JFIF / Exif / Adobe variants
        if b"JFIF" in head or b"Exif" in head or b"Adobe" in head:
            return True

        # Fallback: scan first 256 B for at least one structural marker
        # (DQT 0xDB, SOF0-SOF15 0xC0-0xCF, SOS 0xDA, DRI 0xDD)
        scan = file_bytes[:256]
        limit = len(scan) - 1
        for i in range(limit):
            if scan[i] != 0xFF:
                continue
            b = scan[i + 1]
            if b == 0xDB or (0xC0 <= b <= 0xCF) or b in (0xDA, 0xDD):
                return True
        return False

    def measure(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
        read_at: ReadAt | None,
        abs_offset: int,
    ) -> Measurement | None:
        view = SourceView(data, start, read_at, abs_offset)
        walked = walk_jpeg(view.get)
        if walked is None:
            # Headers that cannot be walked even with the whole source at hand:
            # random bytes that happen to start with FF D8 FF.
            return REJECT if view.can_read_ahead else None
        size, integrity = walked
        # A broken walk may have run into the next file: claim only complete photos.
        return Measurement(size, integrity, claims=integrity == 100)

    def estimate_size(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
    ) -> tuple[int, int]:
        """
        Locate the end of a JPEG starting at `start` within `data` only.

        The structural walk is authoritative. A naive FF D9 search is only a
        last resort when the headers cannot be walked: it would otherwise stop
        at the end of the EXIF thumbnail of every camera photo.
        """
        walked = self._parse_structure(data, start)
        if walked[1] != 75:
            return walked
        end = data.find(b"\xFF\xD9", start + 4)
        if end != -1 and end - start + 2 >= _FRAGMENT_MIN_SIZE:
            return max(1, (end - start + 2) // 1024), 75
        return walked

    def _parse_structure(self, data: bytes, start: int) -> tuple[int, int]:
        """
        Walk the JPEG at `start` inside `data` and return (size_kb, integrity):
        100 at EOI, 70 when the scan data ends without EOI (fragment), and
        (default_size_kb, 75) when the headers cannot be walked.
        """

        def get(rel: int, length: int) -> bytes:
            lo = start + rel
            return data[lo: lo + length]

        walked = walk_jpeg(get, len(data) - start)
        if walked is None:
            return self.default_size_kb, 75
        size, integrity = walked
        return max(1, -(-size // 1024)), integrity
