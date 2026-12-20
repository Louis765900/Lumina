"""
Lumina — read-ahead view used by container plugins (AVI, ASF, MPEG-PS).

A carved candidate is first seen inside the scanner's in-memory block, which
can be as small as 512 KB. Container formats store their real size in a
header or need a structural walk that goes far beyond that block, so this
view serves bytes from the block when possible and otherwise from an
optional ``read_at(abs_offset, length) -> bytes`` callable supplied by the
scanner. Read errors (bad sectors, end of device) surface as short reads,
which callers treat as "structure ends here".

The module name starts with an underscore so the plugin loader skips it.
"""

from __future__ import annotations

from collections.abc import Callable

ReadAt = Callable[[int, int], bytes]

_WINDOW = 1024 * 1024


class SourceView:
    """Bytes relative to a candidate's header, from the block or the source."""

    def __init__(
        self,
        data: bytes,
        start: int,
        read_at: ReadAt | None = None,
        abs_offset: int | None = None,
    ) -> None:
        self._data = data
        self._start = start
        self._read_at = read_at
        self._abs = abs_offset
        self._cache_rel = -1
        self._cache = b""
        self.reads = 0

    @property
    def can_read_ahead(self) -> bool:
        return self._read_at is not None and self._abs is not None

    def get(self, rel: int, length: int) -> bytes:
        """Return up to `length` bytes at `rel` (relative to the header)."""
        if rel < 0 or length <= 0:
            return b""
        lo = self._start + rel
        if lo + length <= len(self._data):
            return self._data[lo: lo + length]
        if not self.can_read_ahead:
            return self._data[lo: lo + length] if lo < len(self._data) else b""

        c0 = self._cache_rel
        if c0 >= 0 and c0 <= rel and rel + length <= c0 + len(self._cache):
            return self._cache[rel - c0: rel - c0 + length]

        want = max(length, _WINDOW)
        assert self._read_at is not None and self._abs is not None
        try:
            chunk = self._read_at(self._abs + rel, want)
        except OSError:
            chunk = b""
        self.reads += 1
        self._cache_rel = rel
        self._cache = chunk or b""
        return self._cache[:length]

    def find(self, needle: bytes, rel_from: int, rel_limit: int) -> int:
        """Return the first relative offset of `needle` in [rel_from, rel_limit), or -1."""
        step = _WINDOW
        pos = rel_from
        overlap = len(needle) - 1
        while pos < rel_limit:
            chunk = self.get(pos, min(step + overlap, rel_limit - pos + overlap))
            if not chunk:
                return -1
            hit = chunk.find(needle)
            if hit != -1 and pos + hit < rel_limit:
                return pos + hit
            if len(chunk) <= overlap:
                return -1
            pos += len(chunk) - overlap
        return -1
