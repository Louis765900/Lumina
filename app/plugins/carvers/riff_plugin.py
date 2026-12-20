"""
Lumina — RIFF container carver plugin (AVI, WAV, WebP, VideoCD .dat, MIDI, ANI).

A RIFF file starts with::

    "RIFF"  u32 LE size  4CC form-type   chunk chunk chunk …

and its total length is exactly ``size + 8`` (plus one pad byte if odd).
Digital cameras of the 2000s recorded MJPEG **AVI** clips; Video CDs store
MPEG-1 inside **RIFF/CDXA** (`AVSEQ01.DAT`). Both were previously sized with
a 700 MB guess; this plugin reads the real size from the header.

Large AVI files (> 1 GB, OpenDML) continue with extra ``RIFF … AVIX``
blocks right after the first one; they are appended to the size.

Verification: the top-level chunks are walked (``LIST hdrl``, ``LIST movi``,
``idx1`` …). When the walk lands exactly on the declared end, the size is
trusted (integrity 100) and the range is *claimed*, so the JPEG frames
inside an MJPEG AVI are not reported as thousands of separate photos.
"""

from __future__ import annotations

import struct

from ._source_view import SourceView
from .base_plugin import BaseCarverPlugin, Measurement

_FORMS: dict[bytes, str] = {
    b"AVI ": ".avi",
    b"WAVE": ".wav",
    b"WEBP": ".webp",
    b"CDXA": ".dat",
    b"RMID": ".mid",
    b"ACON": ".ani",
}

_MAX_TOP_CHUNKS = 100_000
_MAX_AVIX = 512


def _is_fourcc(b: bytes) -> bool:
    return len(b) == 4 and all(0x20 <= c <= 0x7E for c in b)


class RiffPlugin(BaseCarverPlugin):
    extension = ".avi"
    category = "video"
    min_size = 16
    default_size_kb = 1024
    # Only extensions whose legacy SIGNATURES this plugin replaces (RIFF).
    handled_extensions = (".avi",)

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [(b"RIFF", None)]

    def validate_mime(self, file_bytes: bytes) -> bool:
        if len(file_bytes) < 16 or file_bytes[:4] != b"RIFF":
            return False
        if file_bytes[8:12] not in _FORMS:
            return False
        size = struct.unpack_from("<I", file_bytes, 4)[0]
        # size 0 / 0xFFFFFFFF = recording that was never finalised: still valid.
        if 0 < size < 4:
            return False
        return _is_fourcc(file_bytes[12:16])

    def refine_extension(self, data: bytes, idx: int) -> str:
        return _FORMS.get(data[idx + 8: idx + 12], ".avi")

    def measure(self, data, start, footer, read_at, abs_offset):
        view = SourceView(data, start, read_at, abs_offset)
        head = view.get(0, 12)
        if len(head) < 12:
            return None
        declared = struct.unpack_from("<I", head, 4)[0]
        form = head[8:12]

        if declared in (0, 0xFFFFFFFF) or declared < 4:
            # Unfinalised recording: keep the chunks that are really there.
            end = self._walk(view, 12, None)
            if end <= 12:
                return None
            return Measurement(end, 70, False)

        total = 8 + declared + (declared & 1)
        walked = self._walk(view, 12, total)
        verified = walked == total

        if form == b"AVI ":
            # OpenDML: RIFF AVIX extensions follow the first RIFF.
            for _ in range(_MAX_AVIX):
                nxt = view.get(total, 12)
                if len(nxt) < 12 or nxt[:4] != b"RIFF" or nxt[8:12] != b"AVIX":
                    break
                ext_size = struct.unpack_from("<I", nxt, 4)[0]
                if ext_size < 4:
                    break
                total += 8 + ext_size + (ext_size & 1)

        if verified:
            return Measurement(total, 100, True)
        if walked > 12 and not view.can_read_ahead and walked >= len(data) - start - 8:
            # Walk only stopped because the block ended: header size is plausible.
            return Measurement(total, 75, False)
        # Structure broken before the declared end: truncated or fragmented file.
        return Measurement(total, 70, False)

    @staticmethod
    def _walk(view: SourceView, pos: int, limit: int | None) -> int:
        """Walk top-level chunks; return where the walk stopped."""
        for _ in range(_MAX_TOP_CHUNKS):
            if limit is not None and pos >= limit:
                return pos
            hdr = view.get(pos, 8)
            if len(hdr) < 8 or not _is_fourcc(hdr[:4]):
                return pos
            size = struct.unpack_from("<I", hdr, 4)[0]
            nxt = pos + 8 + size + (size & 1)
            if limit is not None and nxt > limit:
                # Tolerate a missing pad byte on the very last chunk.
                return limit if nxt - 1 == limit else pos
            if limit is None and size == 0 and hdr[:4] in (b"LIST",):
                return pos
            pos = nxt
        return pos
