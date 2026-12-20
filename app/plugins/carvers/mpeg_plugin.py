"""
Lumina — MPEG program/video stream carver plugin (.mpg, .vob, .m2v).

MPEG files carry no total size. Two cases:

* **Program stream** (``00 00 01 BA`` pack header — camcorders, DVD .VOB,
  VideoCD): the file is a chain of packs and PES packets, each with an
  explicit length. The plugin walks that chain packet by packet until the
  program end code ``00 00 01 B9`` (integrity 100) or until the chain breaks
  (end of file followed by slack or other data: integrity 75). The walked
  range is *claimed*, so the pack headers inside the file are not reported
  as thousands of extra videos.
* **Elementary video stream** (``00 00 01 B3`` sequence header): size runs to
  the sequence end code ``00 00 01 B7``, searched up to 64 MB ahead.

Pack headers are validated bit by bit (MPEG-1 and MPEG-2 marker bits), which
rejects nearly every random ``00 00 01 BA`` found in other data.
"""

from __future__ import annotations

import struct

from ._source_view import SourceView
from .base_plugin import BaseCarverPlugin, Measurement

_PACK = b"\x00\x00\x01\xba"
_SEQ = b"\x00\x00\x01\xb3"
_PROGRAM_END = b"\x00\x00\x01\xb9"
_SEQ_END = b"\x00\x00\x01\xb7"

_MAX_WALK = 8 * 1024 * 1024 * 1024  # 8 GiB
_MAX_ES_SEARCH = 64 * 1024 * 1024
_MIN_PACKS = 2


def _pack_length(b: bytes) -> int:
    """Length of the pack header in `b` (starting at 00 00 01 BA), 0 if invalid."""
    if len(b) < 12 or b[:4] != _PACK:
        return 0
    b4 = b[4]
    if b4 & 0xC0 == 0x40:  # MPEG-2: '01' + SCR with marker bits
        if len(b) < 14:
            return 0
        if not (b4 & 0x04 and b[6] & 0x04 and b[8] & 0x04 and b[9] & 0x01 and b[12] & 0x03 == 0x03):
            return 0
        return 14 + (b[13] & 0x07)
    if b4 & 0xF0 == 0x20:  # MPEG-1: '0010' + SCR with marker bits
        if not (b4 & 0x01 and b[6] & 0x01 and b[8] & 0x01 and b[9] & 0x80 and b[11] & 0x01):
            return 0
        return 12
    return 0


class MpegPlugin(BaseCarverPlugin):
    extension = ".mpg"
    category = "video"
    min_size = 12
    default_size_kb = 1024
    handled_extensions = (".mpg", ".mpeg", ".vob", ".m2v")

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [(_PACK, _PROGRAM_END), (_SEQ, _SEQ_END)]

    def validate_mime(self, file_bytes: bytes) -> bool:
        if file_bytes[:4] == _PACK:
            return _pack_length(file_bytes) > 0
        if file_bytes[:4] == _SEQ:
            if len(file_bytes) < 12:
                return False
            width = (file_bytes[4] << 4) | (file_bytes[5] >> 4)
            height = ((file_bytes[5] & 0x0F) << 8) | file_bytes[6]
            aspect = file_bytes[7] >> 4
            rate = file_bytes[7] & 0x0F
            if not (16 <= width <= 4096 and 16 <= height <= 4096 and 1 <= aspect <= 14 and 1 <= rate <= 8):
                return False
            if not file_bytes[10] & 0x20:  # marker bit after the bit rate
                return False
            # A real stream goes on with a GOP or a picture header.
            tail = file_bytes[12:]
            return b"\x00\x00\x01\xb8" in tail or b"\x00\x00\x01\x00" in tail
        return False

    def refine_extension(self, data: bytes, idx: int) -> str:
        if data[idx: idx + 4] == _SEQ:
            return ".m2v"
        plen = _pack_length(data[idx: idx + 24])
        if plen and data[idx + 4] & 0xC0 == 0x40:
            # DVD VOBs start with a navigation pack: system header + PCI (0xBF).
            window = data[idx + plen: idx + 2048]
            if window[:4] == b"\x00\x00\x01\xbb":
                sys_len = struct.unpack_from(">H", window, 4)[0] if len(window) >= 6 else 0
                nxt = window[6 + sys_len: 6 + sys_len + 4]
                if nxt == b"\x00\x00\x01\xbf":
                    return ".vob"
        return ".mpg"

    def measure(self, data, start, footer, read_at, abs_offset):
        view = SourceView(data, start, read_at, abs_offset)
        head = view.get(0, 4)
        if head == _PACK:
            return self._walk_program_stream(view)
        if head == _SEQ:
            end = view.find(_SEQ_END, 4, _MAX_ES_SEARCH)
            if end != -1:
                return Measurement(end + 4, 100, False)
            return None
        return None

    @staticmethod
    def _walk_program_stream(view: SourceView) -> Measurement | None:
        pos = 0
        packs = 0
        while pos < _MAX_WALK:
            hdr = view.get(pos, 24)
            if len(hdr) < 4 or hdr[:3] != b"\x00\x00\x01":
                break
            sid = hdr[3]
            if sid == 0xBA:
                plen = _pack_length(hdr)
                if not plen:
                    break
                pos += plen
                packs += 1
            elif sid == 0xB9:
                return Measurement(pos + 4, 100, packs >= _MIN_PACKS)
            elif sid == 0xBB or sid >= 0xBC:
                if len(hdr) < 6:
                    break
                pos += 6 + struct.unpack_from(">H", hdr, 4)[0]
            else:
                break
        if packs < 1 or pos <= 0:
            return None
        return Measurement(pos, 75, packs >= _MIN_PACKS)
