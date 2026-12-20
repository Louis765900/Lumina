"""
Lumina — MP3 / MP2 / AAC (ADTS) carver plugin.

MPEG audio has no file header: a file is a chain of frames, each starting
with an 11- or 12-bit sync word and announcing its own length. The two-byte
sync patterns (FF FB, FF F1…) appear about 64 times per megabyte of
compressed data, so a hit is kept only when it starts a chain of at least
`_MIN_FRAMES` frames whose headers agree (same version, layer and sample
rate; same profile, rate and channels for AAC). Random bytes essentially
never pass; a real file always does.

The chain is walked through the source to the last frame, which gives the
exact size, and the file is claimed so the thousands of frame headers
inside it are not reported again. An ID3v2 tag in front and an ID3v1 tag
("TAG", 128 bytes) at the end are included.

Integrity: 100 when the end is confirmed (ID3v1 tag, or the byte count of a
Xing/Info/VBRI header), 90 when the chain simply ends (most likely the end
of the file, possibly a fragment), 60 when a Xing/VBRI header says the
stream is longer than what was found.
"""

from __future__ import annotations

import struct

from ._source_view import ReadAt, SourceView
from .base_plugin import REJECT, BaseCarverPlugin, Measurement

_MIN_FRAMES = 6
_MAX_AUDIO = 512 * 1024 * 1024
_ID3_SEARCH = 64 * 1024

# Bitrates in kbit/s, indexed [version_is_mpeg1][layer][index]; layer 1..3.
_BITRATES = {
    (True, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
# Sample rates indexed by the 2-bit version field (0 = 2.5, 2 = 2, 3 = 1).
_RATES = {0: (11025, 12000, 8000), 2: (22050, 24000, 16000), 3: (44100, 48000, 32000)}
_LAYER = {1: 3, 2: 2, 3: 1}  # header layer bits -> layer number


def mp3_frame(h: bytes) -> tuple[int, int] | None:
    """Return (frame_length, stream_key) for an MPEG audio frame header."""
    if len(h) < 4 or h[0] != 0xFF or h[1] & 0xE0 != 0xE0:
        return None
    version = (h[1] >> 3) & 3
    layer_bits = (h[1] >> 1) & 3
    if version == 1 or layer_bits == 0:
        return None
    br_index = h[2] >> 4
    sr_index = (h[2] >> 2) & 3
    if br_index in (0, 15) or sr_index == 3 or h[3] & 3 == 2:  # emphasis 2 reserved
        return None
    layer = _LAYER[layer_bits]
    mpeg1 = version == 3
    bitrate = _BITRATES[(mpeg1, layer)][br_index] * 1000
    rate = _RATES[version][sr_index]
    pad = (h[2] >> 1) & 1
    if layer == 1:
        length = (12 * bitrate // rate + pad) * 4
    elif layer == 3 and not mpeg1:
        length = 72 * bitrate // rate + pad
    else:
        length = 144 * bitrate // rate + pad
    key = (h[1] & 0xFE) << 8 | (h[2] & 0x0C)  # version, layer, sample rate
    return length, key


def adts_frame(h: bytes) -> tuple[int, int] | None:
    """Return (frame_length, stream_key) for an AAC ADTS frame header."""
    if len(h) < 7 or h[0] != 0xFF or h[1] & 0xF6 != 0xF0:
        return None
    sr_index = (h[2] >> 2) & 0xF
    if sr_index > 12:
        return None
    length = ((h[3] & 3) << 11) | (h[4] << 3) | (h[5] >> 5)
    header = 7 if h[1] & 1 else 9
    if length <= header:
        return None
    key = (h[1] << 16) | ((h[2] & 0xFD) << 8) | (h[3] & 0xC0)  # id, profile, rate, channels
    return length, key


def _chain(view: SourceView, pos: int, parse, limit: int) -> tuple[int, int]:
    """Walk frames from `pos`; return (frame_count, end_offset)."""
    first = parse(view.get(pos, 7))
    if first is None:
        return 0, pos
    key = first[1]
    count = 0
    while pos < limit:
        frame = parse(view.get(pos, 7))
        if frame is None or frame[1] != key:
            break
        length = frame[0]
        if not view.get(pos + length - 1, 1):  # truncated last frame
            break
        pos += length
        count += 1
    return count, pos


def _quick_chain(b: bytes, parse, need: int) -> bool:
    """Check up to `need` chained frames inside an in-memory window."""
    first = parse(b[:7])
    if first is None:
        return False
    pos, key, seen = 0, first[1], 0
    while seen < need:
        frame = parse(b[pos : pos + 7])
        if frame is None or frame[1] != key:
            return False
        seen += 1
        pos += frame[0]
        if pos + 7 > len(b):
            return True  # window exhausted: measure() decides
    return True


def _id3v2_size(h: bytes) -> int | None:
    if len(h) < 10 or h[:3] != b"ID3" or not 2 <= h[3] <= 4 or h[4] == 0xFF:
        return None
    flags = h[5]
    allowed = {2: 0xC0, 3: 0xE0, 4: 0xF0}[h[3]]
    if flags & ~allowed & 0xFF or any(c & 0x80 for c in h[6:10]):
        return None
    size = (h[6] << 21) | (h[7] << 14) | (h[8] << 7) | h[9]
    return 10 + size + (10 if h[3] == 4 and flags & 0x10 else 0)


def _declared_bytes(frame: bytes) -> int | None:
    """Stream byte count from a Xing/Info or VBRI header in the first frame."""
    for tag in (b"Xing", b"Info"):
        i = frame.find(tag, 4, 64)
        if i != -1 and len(frame) >= i + 16:
            flags = struct.unpack_from(">I", frame, i + 4)[0]
            if flags & 2:
                at = i + 8 + (4 if flags & 1 else 0)
                return int(struct.unpack_from(">I", frame, at)[0])
    if frame[36:40] == b"VBRI" and len(frame) >= 50:
        return int(struct.unpack_from(">I", frame, 46)[0])
    return None


class MpegAudioPlugin(BaseCarverPlugin):
    extension = ".mp3"
    category = "audio"
    min_size = 7
    default_size_kb = 4096
    handled_extensions = (".mp3", ".mp2", ".aac")

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [
            (b"\xff\xfb", None),  # MPEG-1 Layer III
            (b"\xff\xfa", None),  # MPEG-1 Layer III, CRC
            (b"\xff\xf3", None),  # MPEG-2 Layer III
            (b"\xff\xf2", None),  # MPEG-2 Layer III, CRC
            (b"ID3", None),  # ID3v2 tag in front of the frames
            (b"\xff\xf1", None),  # AAC ADTS, MPEG-4
            (b"\xff\xf9", None),  # AAC ADTS, MPEG-2
        ]

    def refine_extension(self, data: bytes, idx: int) -> str:
        return ".aac" if data[idx + 1 : idx + 2] in (b"\xf1", b"\xf9") else ".mp3"

    def validate_mime(self, file_bytes: bytes) -> bool:
        if file_bytes[:3] == b"ID3":
            return _id3v2_size(file_bytes) is not None
        parse = adts_frame if file_bytes[1] in (0xF1, 0xF9) else mp3_frame
        return _quick_chain(file_bytes, parse, 4)

    def measure(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
        read_at: ReadAt | None,
        abs_offset: int,
    ) -> Measurement | None:
        view = SourceView(data, start, read_at, abs_offset)
        head = view.get(0, 10)
        audio = 0
        if head[:3] == b"ID3":
            tag = _id3v2_size(head)
            if tag is None:
                return REJECT
            audio = self._find_stream(view, tag)
            if audio < 0:
                return REJECT
        parse = (
            adts_frame
            if view.get(audio + 1, 1) in (b"\xf1", b"\xf9", b"\xf0", b"\xf8")
            else mp3_frame
        )
        count, end = _chain(view, audio, parse, _MAX_AUDIO)
        if count < _MIN_FRAMES:
            return REJECT

        ext = ".aac" if parse is adts_frame else ".mp3"
        integrity = 90
        if parse is mp3_frame:
            layer = _LAYER[(view.get(audio + 1, 1)[0] >> 1) & 3]
            ext = ".mp2" if layer == 2 else ".mp3"
            declared = _declared_bytes(view.get(audio, 200))
            if declared is not None:
                integrity = 100 if declared <= end - audio + 4 else 60
        if view.get(end, 3) == b"TAG" and len(view.get(end + 127, 1)) == 1:
            end += 128
            integrity = 100
        return Measurement(end, integrity, claims=True, ext=ext)

    @staticmethod
    def _find_stream(view: SourceView, tag_end: int) -> int:
        """First offset at or after the ID3v2 tag where a frame chain starts."""
        window = view.get(tag_end, _ID3_SEARCH)
        i = window.find(b"\xff")
        while i != -1:
            parse = (
                adts_frame
                if window[i + 1 : i + 2] in (b"\xf1", b"\xf9", b"\xf0", b"\xf8")
                else mp3_frame
            )
            if parse(window[i : i + 7]) is not None:
                count, _ = _chain(view, tag_end + i, parse, tag_end + i + 64 * 1024)
                if count >= _MIN_FRAMES:
                    return tag_end + i
            i = window.find(b"\xff", i + 1)
        return -1
