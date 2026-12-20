"""
Lumina — QuickTime / ISO-BMFF structure walker shared by the MP4 and
QuickTime carver plugins.

A movie file is a sequence of top-level atoms (u32 size BE + 4-char type;
size 1 = a u64 size follows, size 0 = up to the end of the file). The real
file length is the end of the last top-level atom, and a file is a playable
movie when it holds a ``moov`` (the index) and an ``mdat`` (the samples) and
the index points into that ``mdat``.

All reads go through :class:`SourceView`, so a 700 MB video found in a
512 KB scan block is measured by reading a few atom headers further on.
The module name starts with an underscore so the plugin loader skips it.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from ._source_view import ReadAt, SourceView

# Atoms that may appear at the top level of a movie file. Anything else ends
# the walk: it is the data that follows the file on the disk.
TOP_LEVEL_ATOMS: frozenset[bytes] = frozenset(
    {
        b"ftyp",
        b"moov",
        b"mdat",
        b"moof",
        b"mfra",
        b"free",
        b"skip",
        b"wide",
        b"pdin",
        b"pnot",
        b"PICT",
        b"styp",
        b"sidx",
        b"ssix",
        b"prft",
        b"uuid",
        b"meta",
        b"junk",
    }
)

# Atoms that can sit before moov/mdat at the very start of a file (used to
# find where a file really begins). free/skip are left out: the tail of the
# previous file on the disk often ends with one.
LEADING_ATOMS: tuple[bytes, ...] = (b"ftyp", b"wide", b"pnot", b"PICT")

# Children of moov that QuickTime and MP4 writers use.
_MOOV_CHILDREN: frozenset[bytes] = frozenset(
    {
        b"mvhd",
        b"trak",
        b"udta",
        b"iods",
        b"cmov",
        b"rmra",
        b"clip",
        b"ctab",
        b"meta",
        b"mvex",
        b"free",
        b"skip",
        b"wide",
        b"uuid",
        b"prfl",
        b"htka",
        b"pdin",
        b"ipmc",
        b"crgn",
        b"kmat",
    }
)

_MAX_ATOMS = 100_000
_MAX_CHILDREN = 4_096


@dataclass
class MovieLayout:
    """What a walk of the top-level atoms found."""

    end: int = 0  # bytes from the file start to the end of the last atom
    atoms: list[tuple[bytes, int, int]] = field(default_factory=list)  # (type, rel, size)
    truncated: bool = False  # the last atom runs past the end of the source
    to_eof: bool = False  # an atom declared "size 0" (extends to end of file)

    def types(self) -> list[bytes]:
        return [t for t, _, _ in self.atoms]

    def first(self, atom: bytes) -> tuple[int, int] | None:
        for t, rel, size in self.atoms:
            if t == atom:
                return rel, size
        return None

    @property
    def has_movie(self) -> bool:
        types = self.types()
        return b"moov" in types and (b"mdat" in types or b"moof" in types)


def _atom_header(view: SourceView, rel: int) -> tuple[bytes, int, int] | None:
    """(type, size, header_len) of the atom at *rel*, or None."""
    hdr = view.get(rel, 16)
    if len(hdr) < 8:
        return None
    size = struct.unpack_from(">I", hdr, 0)[0]
    atype = hdr[4:8]
    hlen = 8
    if size == 1:
        if len(hdr) < 16:
            return None
        size = struct.unpack_from(">Q", hdr, 8)[0]
        hlen = 16
    return atype, size, hlen


def walk_top_level(view: SourceView, rel: int = 0) -> MovieLayout:
    """Walk top-level atoms from *rel* (the file start, relative to the view)."""
    layout = MovieLayout(end=rel)
    pos = rel
    while len(layout.atoms) < _MAX_ATOMS:
        head = _atom_header(view, pos)
        if head is None:
            break
        atype, size, hlen = head
        if atype not in TOP_LEVEL_ATOMS or (atype == b"ftyp" and layout.atoms):
            break  # not ours: whatever follows the file on the disk
        seen = layout.types()
        if atype == b"moov" and b"moov" in seen:
            break  # one index per file: this is the next movie
        if layout.has_movie and atype in (b"mdat", b"wide", b"pnot", b"PICT"):
            break  # the movie is complete: the next file starts here
        if size == 0:
            layout.atoms.append((atype, pos, 0))
            layout.to_eof = True
            break
        if size < hlen:
            break
        if not view.get(pos + size - 1, 1):
            # The source ends (or is unreadable) inside this atom.
            layout.atoms.append((atype, pos, size))
            layout.end = pos + size
            layout.truncated = True
            break
        layout.atoms.append((atype, pos, size))
        pos += size
        layout.end = pos
    return layout


def children(view: SourceView, rel: int, size: int) -> list[tuple[bytes, int, int]]:
    """(type, rel, size) of the atoms directly inside the atom at *rel*."""
    head = _atom_header(view, rel)
    if head is None:
        return []
    _, _, hlen = head
    out: list[tuple[bytes, int, int]] = []
    pos, end = rel + hlen, rel + size
    while pos + 8 <= end and len(out) < _MAX_CHILDREN:
        child = _atom_header(view, pos)
        if child is None:
            break
        atype, csize, chlen = child
        if csize < chlen or pos + csize > end:
            break
        out.append((atype, pos, csize))
        pos += csize
    return out


def moov_looks_valid(view: SourceView, rel: int, size: int) -> bool:
    """A real movie index: starts with mvhd (or a compressed cmov) and has tracks."""
    kids = children(view, rel, size)
    if not kids:
        return False
    types = [t for t, _, _ in kids]
    if types[0] not in (b"mvhd", b"cmov", b"rmra") and b"mvhd" not in types[:3]:
        return False
    if any(t not in _MOOV_CHILDREN and not t.isalnum() for t in types):
        return False
    return b"cmov" in types or b"rmra" in types or b"trak" in types


def first_chunk_offset(view: SourceView, rel: int, size: int) -> int | None:
    """File offset of the first media chunk (moov/trak/mdia/minf/stbl/stco)."""
    path = (b"trak", b"mdia", b"minf", b"stbl")
    level = [(rel, size)]
    for name in path:
        nxt: list[tuple[int, int]] = []
        for prel, psize in level:
            nxt += [(r, s) for t, r, s in children(view, prel, psize) if t == name]
        if not nxt:
            return None
        level = nxt
    best: int | None = None
    for prel, psize in level:
        for t, r, _s in children(view, prel, psize):
            if t not in (b"stco", b"co64"):
                continue
            body = view.get(r + 8, 16)
            if len(body) < 8 or struct.unpack_from(">I", body, 4)[0] == 0:
                continue
            if t == b"stco":
                value = struct.unpack_from(">I", body, 8)[0] if len(body) >= 12 else None
            else:
                value = struct.unpack_from(">Q", body, 8)[0] if len(body) >= 16 else None
            if value is not None and (best is None or value < best):
                best = value
    return best


def chunks_point_into_mdat(view: SourceView, layout: MovieLayout, file_rel: int) -> bool | None:
    """
    Whether the index's first chunk lies inside the mdat, with offsets counted
    from *file_rel*. None when there is nothing to check (compressed index).
    """
    moov = layout.first(b"moov")
    mdat = layout.first(b"mdat")
    if moov is None or mdat is None:
        return None
    first = first_chunk_offset(view, *moov)
    if first is None:
        return None
    m_rel, m_size = mdat
    lo = m_rel - file_rel
    hi = lo + (m_size or (layout.end - m_rel))
    return lo < first < hi


def find_leading_start(view: SourceView, rel: int, max_back: int = 64 * 1024) -> int:
    """
    Where the file really starts when the atom at *rel* is preceded by short
    leading atoms (ftyp, wide, free, pnot...) that end exactly at *rel*.
    Returns *rel* when nothing precedes it. *rel* must be >= 0 and the view
    must be able to read before it (rel counts from a point before the hit).
    """
    start = rel
    for _ in range(4):
        back = min(max_back, start)
        if back < 8:
            break
        window = view.get(start - back, back)
        if len(window) < back:
            break
        found = None
        for atom in LEADING_ATOMS:
            pos = window.rfind(atom)
            while pos >= 4:
                size = struct.unpack_from(">I", window, pos - 4)[0]
                if size == back - (pos - 4):
                    found = start - size
                    break
                pos = window.rfind(atom, 0, pos)
            if found is not None:
                break
        if found is None:
            break
        start = found
    return start


def view_around(
    data: bytes, idx: int, read_at: ReadAt | None, abs_hit: int, back: int
) -> tuple[SourceView, int]:
    """
    A view whose origin lies up to *back* bytes before the hit at data[idx]
    (absolute offset *abs_hit*), and the hit's position in it. Bytes before
    the scan block are fetched with *read_at* when it is available.
    """
    if read_at is None:
        delta = min(back, idx)
        return SourceView(data, idx - delta, None, abs_hit - delta), delta
    delta = min(back, abs_hit)
    if idx >= delta:
        return SourceView(data, idx - delta, read_at, abs_hit - delta), delta
    return SourceView(b"", 0, read_at, abs_hit - delta), delta
