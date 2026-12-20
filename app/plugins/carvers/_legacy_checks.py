"""
Lumina — checks for the signatures of the legacy table (formats without a
plugin of their own).

Most legacy signatures are 3 to 6 bytes long. In compressed data, which is
most of a disk full of photos, music and archives, a 3-byte pattern turns
up about twice per megabyte and a 4-byte one once every 4 GB: each would
become a fake "recovered" file. Every check below looks at the fields that
follow the signature and returns:

* ``REJECT``: the bytes are not a file of this format;
* ``None``: plausible, size left to the legacy estimate;
* a :class:`Measurement`: exact size read from the format (and, when the
  whole file could be read, ``claims=True`` so signatures inside it are not
  reported again). ``lead`` is set for formats whose signature is not at the
  start of the file (tar, ISO 9660, MPEG-TS with timestamps).

The module name starts with an underscore so the plugin loader skips it.
"""

from __future__ import annotations

import bz2
import lzma
import re
import struct
import zlib
from collections.abc import Callable

from ._bmff import view_around
from ._source_view import ReadAt, SourceView
from .base_plugin import REJECT, Measurement

Check = Callable[[bytes, int, ReadAt | None, int], Measurement | None]

_WINDOW = 256 * 1024
_MAX_STREAM = 512 * 1024 * 1024


def _view(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> SourceView:
    return SourceView(data, idx, read_at, abs_hit)


def _done(view: SourceView, size: int, integrity: int = 100, **kw) -> Measurement:
    """Exact size; claimed only when the last byte could be read."""
    if size <= 0:
        return REJECT
    if not view.get(size - 1, 1):
        return Measurement(size, min(integrity, 60), claims=False, **kw)
    return Measurement(size, integrity, claims=True, **kw)


def _u16(b: bytes, at: int, e: str = "<") -> int:
    return int(struct.unpack_from(e + "H", b, at)[0])


def _u32(b: bytes, at: int, e: str = "<") -> int:
    return int(struct.unpack_from(e + "I", b, at)[0])


def _u64(b: bytes, at: int, e: str = "<") -> int:
    return int(struct.unpack_from(e + "Q", b, at)[0])


# ── Compressed streams ───────────────────────────────────────────────────────
def _inflate_end(
    view: SourceView, pos: int, decomp, cap: int = _MAX_STREAM
) -> tuple[int, int, bool] | None:
    """
    Feed the source to `decomp` from `pos` until the stream ends.
    Returns (end_offset, output_bytes, finished) or None on a format error
    before any real output.
    """
    total = 0
    start = pos
    while pos - start < cap:
        chunk = view.get(pos, _WINDOW)
        if not chunk:
            return pos, total, False
        buf = chunk
        try:
            while buf:
                out = decomp.decompress(buf, 1 << 20)
                total += len(out)
                if decomp.eof:
                    return pos + len(chunk) - len(decomp.unused_data), total, True
                buf = getattr(decomp, "unconsumed_tail", b"")
                if not buf and hasattr(decomp, "needs_input") and not decomp.needs_input:
                    buf = b""
                    while not decomp.needs_input and not decomp.eof:
                        total += len(decomp.decompress(b"", 1 << 20))
                    if decomp.eof:
                        return pos + len(chunk) - len(decomp.unused_data), total, True
        except (zlib.error, OSError, EOFError, ValueError):
            return None if total < 65536 else (pos, total, False)
        pos += len(chunk)
    return None


def check_gzip(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 10)
    if len(h) < 10 or h[3] & 0xE0 or h[8] not in (0, 2, 4) or (h[9] > 13 and h[9] != 255):
        return REJECT
    flags, pos = h[3], 10
    if flags & 4:
        extra = v.get(pos, 2)
        if len(extra) < 2:
            return REJECT
        pos += 2 + _u16(extra, 0)
    for bit in (8, 16):  # file name, comment: zero-terminated
        if flags & bit:
            text = v.get(pos, 1024)
            end = text.find(b"\x00")
            if end < 0:
                return REJECT
            pos += end + 1
    if flags & 2:
        pos += 2
    res = _inflate_end(v, pos, zlib.decompressobj(-15))
    if res is None:
        return REJECT
    end, total, finished = res
    if not finished:
        return Measurement(end, 60) if total else REJECT
    trailer = v.get(end, 8)
    if len(trailer) < 8:
        return Measurement(end, 60)
    ok = _u32(trailer, 4) == total & 0xFFFFFFFF
    return _done(v, end + 8, 100 if ok else 70)


def check_bzip2(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 10)
    if (
        len(h) < 10
        or h[3:4] not in b"123456789"
        or h[4:10] not in (b"1AY&SY", b"\x17\x72\x45\x38\x50\x90")
    ):
        return REJECT
    res = _inflate_end(v, 0, bz2.BZ2Decompressor(), cap=128 * 1024 * 1024)
    if res is None:
        return REJECT
    end, total, finished = res
    if not finished:
        return Measurement(end, 60) if total else None
    return _done(v, end)


def check_xz(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    h = _view(data, idx, read_at, abs_hit).get(0, 12)
    if len(h) < 12 or h[6] != 0 or h[7] not in (0, 1, 4, 10) or zlib.crc32(h[6:8]) != _u32(h, 8):
        return REJECT
    v = _view(data, idx, read_at, abs_hit)
    res = _inflate_end(v, 0, lzma.LZMADecompressor(format=lzma.FORMAT_XZ), cap=128 * 1024 * 1024)
    if res is None:
        return REJECT
    end, total, finished = res
    if not finished:
        return Measurement(end, 60) if total else None
    # Stream padding (zero bytes, multiple of 4) may follow the footer.
    return _done(v, end)


def check_7z(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 32)
    if len(h) < 32 or h[6] != 0 or zlib.crc32(h[12:32]) != _u32(h, 8):
        return REJECT
    size = 32 + _u64(h, 12) + _u64(h, 20)
    if size > 64 * 1024**3:
        return REJECT
    return _done(v, size)


def check_cab(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 36)
    if len(h) < 36 or h[24:26] != b"\x03\x01" or _u32(h, 12) != 0:
        return REJECT
    size, files_at = _u32(h, 8), _u32(h, 16)
    if not 36 <= files_at < size:
        return REJECT
    return _done(v, size)


def check_tar(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v, delta = view_around(data, idx, read_at, abs_hit, 257)
    if delta != 257:
        return REJECT

    def header_ok(hdr: bytes) -> bool:
        field = hdr[148:156].split(b"\x00")[0].strip()
        try:
            stored = int(field, 8)
        except ValueError:
            return False
        return stored == sum(hdr[:148]) + 256 + sum(hdr[156:512])

    pos, members, end_marker = 0, 0, False
    while pos < 64 * 1024**3:
        hdr = v.get(pos, 512)
        if len(hdr) < 512:
            break
        if hdr == bytes(512):
            end_marker = True
            pos += 1024 if v.get(pos + 512, 512) == bytes(512) else 512
            break
        if not header_ok(hdr):
            break
        raw = hdr[124:136]
        if raw[0] & 0x80:
            size = int.from_bytes(raw[1:], "big")
        else:
            try:
                size = int(raw.split(b"\x00")[0].strip() or b"0", 8)
            except ValueError:
                break
        pos += 512 + -(-size // 512) * 512
        members += 1
    if members == 0:
        return REJECT
    return _done(v, pos, 100 if end_marker else 70, lead=257)


def check_iso(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    back = 0x8001
    v, delta = view_around(data, idx, read_at, abs_hit, back)
    if delta != back:
        return REJECT
    pvd = v.get(0x8000, 136)
    if len(pvd) < 136 or pvd[0] != 1 or pvd[6] != 1:
        return REJECT
    blocks, block_size = _u32(pvd, 80), _u16(pvd, 128)
    if block_size not in (512, 1024, 2048, 4096) or not 16 < blocks < 1 << 24:
        return REJECT
    return _done(v, blocks * block_size, lead=back)


# ── Audio / video ────────────────────────────────────────────────────────────
def check_aiff(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 12)
    if len(h) < 12 or h[8:12] not in (b"AIFF", b"AIFC"):
        return REJECT
    size = _u32(h, 4, ">") + 8
    if size < 54 or size > _MAX_STREAM * 4:
        return REJECT
    return _done(v, size + (size & 1), ext=".aiff")


def check_flac(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    h = _view(data, idx, read_at, abs_hit).get(0, 18)
    if len(h) < 18 or h[4] & 0x7F != 0 or h[5:8] != b"\x00\x00\x22":
        return REJECT
    min_block, max_block = _u16(h, 8, ">"), _u16(h, 10, ">")
    if not 16 <= min_block <= max_block:
        return REJECT
    return None


def check_ogg(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    first = v.get(0, 27)
    if len(first) < 27 or first[4] != 0 or first[5] & 0xF8 or not first[5] & 0x02:
        return REJECT  # not a stream start (BOS): a page inside a file
    pos, pages, last_flags, ext = 0, 0, 0, ".ogg"
    while pos < _MAX_STREAM * 2:
        h = v.get(pos, 27)
        if len(h) < 27 or h[:4] != b"OggS" or h[4] != 0 or h[5] & 0xF8:
            break
        lacing = v.get(pos + 27, h[26])
        if len(lacing) < h[26]:
            break
        body = sum(lacing)
        if pages == 0:
            head = v.get(pos + 27 + h[26], min(body, 64))
            if head.startswith(b"OpusHead"):
                ext = ".opus"
            elif head.startswith(b"\x80theora"):
                ext = ".ogv"
        nxt = pos + 27 + h[26] + body
        if not v.get(nxt - 1, 1):
            break
        pos, pages, last_flags = nxt, pages + 1, h[5]
    if pages < 2 and not last_flags & 0x04:
        return REJECT
    return _done(v, pos, 100 if last_flags & 0x04 else 70, ext=ext)


def check_flv(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 9)
    if len(h) < 9 or h[4] & 0xFA or _u32(h, 5, ">") != 9:
        return REJECT
    pos, tags = 9, 0
    while pos < _MAX_STREAM * 4:
        t = v.get(pos + 4, 11)
        if len(t) < 11 or t[0] & 0x1F not in (8, 9, 18) or t[8:11] != b"\x00\x00\x00":
            break
        size = int.from_bytes(t[1:4], "big")
        if not v.get(pos + 4 + 11 + size - 1, 1):
            break
        pos += 4 + 11 + size
        tags += 1
    if tags == 0:
        return REJECT
    return _done(v, pos + 4)


def check_ts(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    """MPEG transport stream: 188-byte packets, or 192 with a 4-byte timestamp."""
    probe_view = _view(data, idx, read_at, abs_hit)
    for stride in (188, 192):
        probe = probe_view.get(0, stride * 8)
        if len(probe) == stride * 8 and probe[::stride] == b"\x47" * 8:
            break
    else:
        return REJECT
    # The signature is the PAT packet; other packets (SDT…) may come first.
    back_view, delta = view_around(data, idx, read_at, abs_hit, stride * 256)
    before = 0
    while (
        before * stride + stride <= delta
        and back_view.get(delta - (before + 1) * stride, 1) == b"\x47"
    ):
        before += 1
    lead = before * stride + (stride - 188)
    v, delta = view_around(data, idx, read_at, abs_hit, lead)
    if delta != lead:
        return REJECT
    pos = 0
    while pos < 64 * 1024**3:
        chunk = v.get(pos + stride - 188, stride * 4096)
        whole = len(chunk) // stride
        syncs = chunk[::stride][:whole]
        good = len(syncs) - len(syncs.lstrip(b"\x47"))
        pos += good * stride
        if good < 4096:
            break
    if pos < stride * 8:
        return REJECT
    return _done(v, pos, 90, lead=lead, ext=".m2ts")


def check_ebml(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 64)
    if b"matroska" in h:
        ext = ".mkv"
    elif b"webm" in h:
        ext = ".webm"
    else:
        return REJECT

    def vint(at: int) -> tuple[int, int, bool] | None:
        b = v.get(at, 8)
        if not b or b[0] == 0:
            return None
        n = 9 - b[0].bit_length()
        if len(b) < n:
            return None
        value = int.from_bytes(b[:n], "big") & ((1 << (7 * n)) - 1)
        return value, n, value == (1 << (7 * n)) - 1

    head = vint(4)
    if head is None:
        return REJECT
    pos = 4 + head[1] + head[0]
    if v.get(pos, 4) != b"\x18\x53\x80\x67":
        return None
    seg = vint(pos + 4)
    if seg is None or seg[2]:
        return None  # unknown size (live recording)
    return _done(v, pos + 4 + seg[1] + seg[0], ext=ext)


_RM_CHUNKS = frozenset(
    {b".RMF", b"PROP", b"MDPR", b"CONT", b"DATA", b"INDX", b"RMMD", b"RJMD", b"RMJE"}
)


def check_realmedia(
    data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int
) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    pos, chunks = 0, 0
    while pos < _MAX_STREAM * 4:
        h = v.get(pos, 10)
        if len(h) < 10 or h[:4] not in _RM_CHUNKS:
            break
        size = _u32(h, 4, ">")
        if size < 10 or _u16(h, 8, ">") > 2:
            break
        pos += size
        chunks += 1
    if chunks < 2:
        return REJECT
    return _done(v, pos, 90)


def _after_tags(v: SourceView, pos: int) -> int:
    """Skip an APEv2 tag (with header) and an ID3v1 tag found at `pos`."""
    h = v.get(pos, 32)
    if len(h) == 32 and h[:8] == b"APETAGEX" and _u32(h, 20) & 0x80000000:
        size = _u32(h, 12)
        if 32 <= size <= 16 * 1024 * 1024:
            pos += 32 + size
    if v.get(pos, 3) == b"TAG" and len(v.get(pos + 127, 1)) == 1:
        pos += 128
    return pos


def check_wavpack(
    data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int
) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    pos, blocks = 0, 0
    while pos < _MAX_STREAM * 4:
        h = v.get(pos, 10)
        if len(h) < 10 or h[:4] != b"wvpk":
            break
        size, version = _u32(h, 4), _u16(h, 8)
        if not 24 <= size <= 1 << 24 or not 0x402 <= version <= 0x410:
            break
        pos += 8 + size
        blocks += 1
    if blocks == 0:
        return REJECT
    return _done(v, _after_tags(v, pos), 90)


def check_ape(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    h = _view(data, idx, read_at, abs_hit).get(0, 6)
    if len(h) < 6 or not 3800 <= _u16(h, 4) <= 4100:
        return REJECT
    return None


# ── Images / documents ───────────────────────────────────────────────────────
def check_psd(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 26)
    if len(h) < 26 or h[6:12] != bytes(6):
        return REJECT
    version, channels = _u16(h, 4, ">"), _u16(h, 12, ">")
    height, width = _u32(h, 14, ">"), _u32(h, 18, ">")
    depth, mode = _u16(h, 22, ">"), _u16(h, 24, ">")
    limit = 30000 if version == 1 else 300000
    if (
        version not in (1, 2)
        or not 1 <= channels <= 56
        or not 0 < height <= limit
        or not 0 < width <= limit
        or depth not in (1, 8, 16, 32)
        or mode not in (0, 1, 2, 3, 4, 7, 8, 9)
    ):
        return REJECT
    pos = 26
    for wide in (False, False, version == 2):  # colour data, resources, layers
        raw = v.get(pos, 8 if wide else 4)
        if len(raw) < (8 if wide else 4):
            return None
        pos += len(raw) + (_u64(raw, 0, ">") if wide else _u32(raw, 0, ">"))
    comp_raw = v.get(pos, 2)
    if len(comp_raw) < 2:
        return None
    compression = _u16(comp_raw, 0, ">")
    rows = channels * height
    if compression == 0:
        return _done(v, pos + 2 + rows * -(-width * depth // 8))
    if compression == 1:
        unit = 2 if version == 1 else 4
        table = v.get(pos + 2, rows * unit)
        if len(table) < rows * unit:
            return None
        counts = struct.unpack(f">{rows}{'H' if unit == 2 else 'I'}", table)
        return _done(v, pos + 2 + rows * unit + sum(counts))
    return None


def check_wmf(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 40)
    if len(h) < 40:
        return None
    checksum = 0
    for i in range(10):
        checksum ^= _u16(h, 2 * i)
    if checksum != _u16(h, 20) or h[16:20] != bytes(4):
        return REJECT
    mtype, header_words, version = _u16(h, 22), _u16(h, 24), _u16(h, 26)
    if mtype not in (1, 2) or header_words != 9 or version not in (0x100, 0x300):
        return REJECT
    return _done(v, 22 + _u32(h, 28) * 2)


_RTF_BRACES = re.compile(rb"\\[\\{}]|[{}]")


def check_rtf(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    head = v.get(0, 256)
    if any(
        c >= 0x80 or (c < 0x20 and c not in (9, 10, 13))
        for c in head[: head.find(b"}") if b"}" in head else 256]
    ):
        return REJECT  # RTF is 7-bit text; non-ASCII is written as \'xx
    depth, pos = 0, 0
    while pos < 64 * 1024 * 1024:
        chunk = v.get(pos, _WINDOW + 1)
        if not chunk:
            return None
        usable = chunk if len(chunk) <= _WINDOW else chunk[:_WINDOW]
        if usable.endswith(b"\\") and len(chunk) > _WINDOW:
            usable = chunk[: _WINDOW + 1]
        nul = usable.find(b"\x00")
        for m in _RTF_BRACES.finditer(usable):
            if 0 <= nul < m.start():
                return REJECT  # binary bytes inside the text: not an RTF
            tok = m.group()
            if tok == b"{":
                depth += 1
            elif tok == b"}":
                depth -= 1
                if depth == 0:
                    return _done(v, pos + m.end())
        if nul >= 0:
            return REJECT
        if len(chunk) <= _WINDOW:
            return None
        pos += len(usable)
    return None


def check_pst(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 0xC0)
    if len(h) < 0xC0 or h[8:10] != b"SM":
        return REJECT
    version = _u16(h, 10)
    if version in (14, 15):
        size = _u32(h, 0xA8)
    elif version >= 23:
        size = _u64(h, 0xB8)
    else:
        return REJECT
    if not 512 < size < 64 * 1024**3:
        return REJECT
    return _done(v, size)


def check_vmdk(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    h = _view(data, idx, read_at, abs_hit).get(0, 8)
    if len(h) < 8:
        return None
    version = _u32(h, 4)
    ok = version == 1 if h[:4] == b"COWD" else 1 <= version <= 3
    return None if ok else REJECT


# ── Executables ──────────────────────────────────────────────────────────────
def check_elf(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 64)
    if len(h) < 52 or h[4] not in (1, 2) or h[5] not in (1, 2) or h[6] != 1:
        return REJECT
    e = "<" if h[5] == 1 else ">"
    if not 1 <= _u16(h, 16, e) <= 4 or _u32(h, 20, e) != 1:
        return REJECT
    if h[4] == 1:
        shoff, shentsize, shnum = _u32(h, 32, e), _u16(h, 46, e), _u16(h, 48, e)
    else:
        if len(h) < 64:
            return None
        shoff, shentsize, shnum = _u64(h, 40, e), _u16(h, 58, e), _u16(h, 60, e)
    if not shoff or shentsize not in (40, 64) or not 0 < shnum < 4096:
        return None
    end = shoff + shentsize * shnum
    table = v.get(shoff, shentsize * shnum)
    if len(table) == shentsize * shnum:
        for i in range(shnum):
            s = table[i * shentsize : (i + 1) * shentsize]
            if h[4] == 1:
                stype, off, size = _u32(s, 4, e), _u32(s, 16, e), _u32(s, 20, e)
            else:
                stype, off, size = _u32(s, 4, e), _u64(s, 24, e), _u64(s, 32, e)
            if stype != 8:  # SHT_NOBITS has no bytes in the file
                end = max(end, off + size)
    if end > 4 * 1024**3:
        return REJECT
    return _done(v, end)


def check_java_class(
    data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int
) -> Measurement | None:
    h = _view(data, idx, read_at, abs_hit).get(0, 8)
    if len(h) < 8 or not 45 <= _u16(h, 6, ">") <= 70 or _u16(h, 4, ">") not in (0, 3, 0xFFFF):
        return REJECT
    return None


def check_swf(data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int) -> Measurement | None:
    v = _view(data, idx, read_at, abs_hit)
    h = v.get(0, 17)
    if len(h) < 17:
        return None
    length = _u32(h, 4)
    if not 1 <= h[3] <= 50 or not 21 <= length <= 256 * 1024 * 1024:
        return REJECT
    if h[:3] == b"FWS":
        if h[8] >> 3 == 0:
            return REJECT
        return _done(v, length)
    if h[:3] == b"ZWS":
        if h[12] >= 225:
            return REJECT
        return _done(v, 17 + _u32(h, 8))
    if h[8] & 0x0F != 8 or (h[8] << 8 | h[9]) % 31:
        return REJECT
    res = _inflate_end(v, 8, zlib.decompressobj(), cap=256 * 1024 * 1024)
    if res is None:
        return REJECT
    end, total, finished = res
    if not finished:
        return Measurement(end, 60) if total else REJECT
    return _done(v, end, 100 if total == length - 8 else 70)


# Checks by signature bytes (the keys of the legacy SIGNATURES table).
CHECKS: dict[bytes, Check] = {
    b"\x1f\x8b\x08": check_gzip,
    b"BZh": check_bzip2,
    b"\xfd7zXZ\x00": check_xz,
    b"7z\xbc\xaf\x27\x1c": check_7z,
    b"MSCF\x00\x00\x00\x00": check_cab,
    b"ustar\x00": check_tar,
    b"ustar  \x00": check_tar,
    b"CD001": check_iso,
    b"FORM": check_aiff,
    b"fLaC": check_flac,
    b"OggS": check_ogg,
    b"OggS\x00\x02\x00\x00\x00\x00\x00\x00\x00\x00": check_ogg,
    b"FLV\x01": check_flv,
    b"\x47\x40\x00\x10": check_ts,
    b"\x1a\x45\xdf\xa3": check_ebml,
    b".RMF\x00": check_realmedia,
    b"wvpk": check_wavpack,
    b"MAC ": check_ape,
    b"8BPS": check_psd,
    b"\xd7\xcd\xc6\x9a": check_wmf,
    b"{\\rtf1": check_rtf,
    b"!BDN": check_pst,
    b"KDMV": check_vmdk,
    b"COWD": check_vmdk,
    b"\x7fELF": check_elf,
    b"\xca\xfe\xba\xbe": check_java_class,
    b"FWS": check_swf,
    b"CWS": check_swf,
    b"ZWS": check_swf,
}
