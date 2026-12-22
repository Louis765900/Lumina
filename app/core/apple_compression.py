"""
Lumina - files compressed by macOS (decmpfs).

macOS can store a file compressed: its data fork is empty and the packed bytes
sit in the ``com.apple.decmpfs`` attribute (small files) or in the resource
fork, in blocks of 64 KiB. This module gives the original bytes back, for the
three formats macOS uses: zlib, LZVN and LZFSE. Standard library only.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Callable, Iterator
from itertools import pairwise

BLOCK = 0x10000
_MAX_FORK_TABLE = 1 << 20  # blocks: 64 GiB of data

ZLIB, LZVN, PLAIN, LZFSE = "zlib", "lzvn", "plain", "lzfse"
# decmpfs type -> (codec, packed bytes are in the resource fork)
TYPES: dict[int, tuple[str, bool]] = {
    1: (PLAIN, False),
    3: (ZLIB, False),
    4: (ZLIB, True),
    7: (LZVN, False),
    8: (LZVN, True),
    9: (PLAIN, False),
    10: (PLAIN, True),
    11: (LZFSE, False),
    12: (LZFSE, True),
}


class CompressionError(ValueError):
    """The packed bytes are damaged."""


# ── LZVN ──────────────────────────────────────────────────────────────────────


def lzvn_decode(src: bytes, limit: int = 1 << 26) -> bytes:
    """Decode an LZVN stream. *limit* bounds the output."""
    out = bytearray()
    pos, size, dist = 0, len(src), 0
    try:
        while pos < size and len(out) < limit:
            op = src[pos]
            literals = op >> 6
            match = ((op >> 3) & 7) + 3
            low = op & 7
            if op >= 0xF0:  # match only, previous distance
                literals = 0
                match = op & 15
                pos += 1
                if match == 0:
                    match = src[pos] + 16
                    pos += 1
            elif op >= 0xE0:  # literals only
                match = 0
                literals = op & 15
                pos += 1
                if literals == 0:
                    literals = src[pos] + 16
                    pos += 1
            elif 0xA0 <= op < 0xC0:  # medium distance
                second = src[pos + 1]
                literals = (op >> 3) & 3
                match = (low << 2 | (second & 3)) + 3
                dist = (second | src[pos + 2] << 8) >> 2
                pos += 3
            elif 0x70 <= op < 0x80 or 0xD0 <= op < 0xE0:
                raise CompressionError(f"LZVN opcode {op:#x}")
            elif low == 7:  # large distance
                dist = src[pos + 1] | src[pos + 2] << 8
                pos += 3
            elif low == 6:  # previous distance, or a special opcode
                if op == 0x06:
                    break
                pos += 1
                if op in (0x0E, 0x16):
                    continue
                if op < 0x40:
                    raise CompressionError(f"LZVN opcode {op:#x}")
            else:
                dist = low << 8 | src[pos + 1]
                pos += 2
            if literals:
                if pos + literals > size:
                    raise CompressionError("LZVN literals run past the end")
                out += src[pos : pos + literals]
                pos += literals
            if match:
                _copy_match(out, dist, match)
    except IndexError:
        raise CompressionError("LZVN stream is cut") from None
    return bytes(out)


def _copy_match(out: bytearray, dist: int, length: int) -> None:
    start = len(out) - dist
    if dist == 0 or start < 0:
        raise CompressionError("match before the start of the data")
    if dist >= length:
        out += out[start : start + length]
    else:
        unit = bytes(out[start:])
        out += (unit * (length // dist + 1))[:length]


# ── LZFSE ─────────────────────────────────────────────────────────────────────

_FREQ_BITS = (2, 3, 2, 5, 2, 3, 2, 8, 2, 3, 2, 5, 2, 3, 2, 14) * 2
_FREQ_VALUE = tuple(
    int(v) for v in ["0", "2", "1", "4", "0", "3", "1", "-1", "0", "2", "1", "5", "0", "3", "1", "-1", "0", "2", "1", "6", "0", "3", "1", "-1", "0", "2", "1", "7", "0", "3", "1", "-1"]
)
_L_EXTRA = (0,) * 16 + (2, 3, 5, 8)
_M_EXTRA = (0,) * 16 + (3, 5, 8, 11)
_D_EXTRA = tuple(i // 4 for i in range(64))


def _bases(extra: tuple[int, ...]) -> tuple[int, ...]:
    bases, base = [], 0
    for bits in extra:
        bases.append(base)
        base += 1 << bits
    return tuple(bases)


_L_BASE, _M_BASE, _D_BASE = _bases(_L_EXTRA), _bases(_M_EXTRA), _bases(_D_EXTRA)


class _BitsFromEnd:
    """LZFSE bit streams are read from their last bit to their first."""

    def __init__(self, data: bytes, spare: int) -> None:
        self._data = data
        self._pos = len(data)
        self._acc = 0
        self._n = 0
        self._refill()
        self._n += spare  # -7..0: unused high bits of the last byte
        if self._n < 0 or self._acc >> self._n:
            raise CompressionError("LZFSE stream header")

    def _refill(self) -> None:
        start = max(0, self._pos - 32)
        chunk = self._data[start : self._pos]
        self._acc = self._acc << (8 * len(chunk)) | int.from_bytes(chunk, "little")
        self._n += 8 * len(chunk)
        self._pos = start

    def pull(self, bits: int) -> int:
        if self._n < bits:
            self._refill()
            if self._n < bits:
                raise CompressionError("LZFSE stream is cut")
        self._n -= bits
        value = self._acc >> self._n
        self._acc &= (1 << self._n) - 1
        return value


def _fse_table(freqs: list[int], states: int) -> list[tuple[int, int, int]]:
    """(bits to read, delta, symbol) of each state."""
    if sum(freqs) > states:
        raise CompressionError("LZFSE frequency table")
    table: list[tuple[int, int, int]] = []
    for symbol, freq in enumerate(freqs):
        if not freq:
            continue
        k = states.bit_length() - freq.bit_length()
        j0 = ((2 * states) >> k) - freq
        for j in range(freq):
            if j < j0:
                table.append((k, ((freq + j) << k) - states, symbol))
            else:
                table.append((k - 1, (j - j0) << (k - 1), symbol))
    return table


def _lzfse_freqs(data: bytes) -> list[int]:
    if not data:
        raise CompressionError("LZFSE block without frequency table")
    bits, left = int.from_bytes(data, "little"), 8 * len(data)
    freqs = []
    for _ in range(20 + 20 + 64 + 256):
        window = bits & 31
        n = _FREQ_BITS[window]
        if n == 8:
            freqs.append(8 + ((bits >> 4) & 15))
        elif n == 14:
            freqs.append(24 + ((bits >> 4) & 0x3FF))
        else:
            freqs.append(_FREQ_VALUE[window])
        bits >>= n
        left -= n
    if left < 0:
        raise CompressionError("LZFSE frequency table is cut")
    return freqs


def _lzfse_block(src: bytes, pos: int, out: bytearray) -> int:
    """Decode one ``bvx2`` block at *pos*; returns the position after it."""
    raw_size, w0, w1, w2 = struct.unpack_from("<IQQQ", src, pos + 4)
    literals = w0 & 0xFFFFF
    literal_bytes = w0 >> 20 & 0xFFFFF
    matches = w0 >> 40 & 0xFFFFF
    literal_spare = (w0 >> 60 & 7) - 7
    states = [w1 >> shift & 0x3FF for shift in (0, 10, 20, 30)]
    lmd_bytes = w1 >> 40 & 0xFFFFF
    lmd_spare = (w1 >> 60 & 7) - 7
    header = w2 & 0xFFFFFFFF
    l_state, m_state, d_state = (w2 >> shift & 0x3FF for shift in (32, 42, 52))
    body = pos + header
    end: int = body + literal_bytes + lmd_bytes
    if header < 32 or end > len(src):
        raise CompressionError("LZFSE block is cut")

    freqs = _lzfse_freqs(src[pos + 32 : body])
    l_table = _fse_table(freqs[:20], 64)
    m_table = _fse_table(freqs[20:40], 64)
    d_table = _fse_table(freqs[40:104], 256)
    lit_table = _fse_table(freqs[104:], 1024)

    text = bytearray()
    if literals:
        pull = _BitsFromEnd(src[body : body + literal_bytes], literal_spare).pull
        while len(text) < literals:
            for i in range(4):
                bits, delta, symbol = lit_table[states[i]]
                states[i] = delta + pull(bits)
                text.append(symbol)

    start, taken, dist = len(out), 0, 0
    if matches:
        pull = _BitsFromEnd(src[body + literal_bytes : end], lmd_spare).pull
        for _ in range(matches):
            bits, delta, symbol = l_table[l_state]
            l_state = delta + pull(bits)
            length = _L_BASE[symbol] + pull(_L_EXTRA[symbol])
            bits, delta, symbol = m_table[m_state]
            m_state = delta + pull(bits)
            match = _M_BASE[symbol] + pull(_M_EXTRA[symbol])
            bits, delta, symbol = d_table[d_state]
            d_state = delta + pull(bits)
            dist = _D_BASE[symbol] + pull(_D_EXTRA[symbol]) or dist
            if length:
                if taken + length > len(text):
                    raise CompressionError("LZFSE literals run past the end")
                out += text[taken : taken + length]
                taken += length
            if match:
                _copy_match(out, dist, match)
    if len(out) - start != raw_size:
        raise CompressionError("LZFSE block has the wrong size")
    return end


def lzfse_decode(src: bytes) -> bytes:
    """Decode an LZFSE stream (``bvx2``, ``bvxn`` and ``bvx-`` blocks)."""
    out = bytearray()
    pos = 0
    try:
        while True:
            magic = src[pos : pos + 4]
            if magic == b"bvx$":
                return bytes(out)
            if magic == b"bvx2":
                pos = _lzfse_block(src, pos, out)
            elif magic == b"bvxn":
                raw_size, packed = struct.unpack_from("<II", src, pos + 4)
                if pos + 12 + packed > len(src):
                    raise CompressionError("LZVN block is cut")
                block = lzvn_decode(src[pos + 12 : pos + 12 + packed])
                if len(block) != raw_size:
                    raise CompressionError("LZVN block has the wrong size")
                out += block
                pos += 12 + packed
            elif magic == b"bvx-":
                raw_size = struct.unpack_from("<I", src, pos + 4)[0]
                if pos + 8 + raw_size > len(src):
                    raise CompressionError("raw block is cut")
                out += src[pos + 8 : pos + 8 + raw_size]
                pos += 8 + raw_size
            else:
                raise CompressionError(f"LZFSE block {magic!r}")
    except (IndexError, struct.error):
        raise CompressionError("LZFSE stream is damaged") from None


# ── decmpfs ───────────────────────────────────────────────────────────────────


def _unpack_block(codec: str, data: bytes) -> bytes:
    """One block. Blocks that did not shrink are stored after a marker byte."""
    if not data:
        raise CompressionError("empty block")
    first = data[0]
    if codec == PLAIN:
        return data[1:]
    if codec == ZLIB:
        if first & 0x0F == 0x0F:
            return data[1:]
        try:
            return zlib.decompressobj().decompress(data)
        except zlib.error as exc:
            raise CompressionError(str(exc)) from None
    if codec == LZVN:
        return data[1:] if first == 0x06 else lzvn_decode(data)
    return data[1:] if first == 0xFF else lzfse_decode(data)


def _fork_blocks(
    codec: str, read: Callable[[int, int], bytes], size: int
) -> list[tuple[int, int]]:
    """(offset, length) of each packed block of a resource fork."""
    count = -(-size // BLOCK)
    if count > _MAX_FORK_TABLE:
        raise CompressionError("impossible size")
    if codec in (LZVN, LZFSE):
        table = read(0, 4 * (count + 1))
        if len(table) < 4 * (count + 1):
            raise CompressionError("block table is cut")
        marks = struct.unpack(f"<{count + 1}I", table)
        return [(a, b - a) for a, b in pairwise(marks)]
    head = read(0, 4)
    if len(head) < 4:
        raise CompressionError("resource fork is cut")
    base = struct.unpack(">I", head)[0] + 4
    table = read(base, 4 + 8 * count)
    if len(table) < 4 + 8 * count or struct.unpack_from("<I", table)[0] < count:
        raise CompressionError("block table is cut")
    return [
        (base + offset, length) for offset, length in struct.iter_unpack("<II", table[4:])
    ]


def iter_unpacked(kind: int, read: Callable[[int, int], bytes], size: int) -> Iterator[bytes]:
    """
    Original bytes of a compressed file, block by block. ``read(offset, length)``
    reads the packed bytes: the attribute after its 16-byte header, or the
    resource fork. Raises :class:`CompressionError` when they are damaged.
    """
    if kind not in TYPES:
        raise CompressionError(f"unknown compression type {kind}")
    codec, in_fork = TYPES[kind]
    if not in_fork:
        packed = read(0, size + 4096)
        yield (packed if kind == 1 else _unpack_block(codec, packed))[:size]
        return
    left = size
    for offset, length in _fork_blocks(codec, read, size):
        if not 0 < length <= 2 * BLOCK:
            raise CompressionError("impossible block length")
        want = min(BLOCK, left)
        block = _unpack_block(codec, read(offset, length))
        if len(block) < want:
            raise CompressionError("block is too short")
        yield block[:want]
        left -= want
