"""
Lumina — classic QuickTime (.mov) carver plugin.

Digital cameras of the late 1990s and early 2000s (Nikon Coolpix, Olympus,
Minolta, Kodak, Casio...) and QuickTime Player itself wrote .mov files that
predate the `ftyp` box: the file starts directly with its media data or its
index, e.g.

    mdat ... moov          camera: samples first, index written at the end
    moov ... mdat          "fast start" files
    wide mdat ... moov     QuickTime Player (8-byte `wide` placeholder)
    pnot PICT moov mdat    files saved with a preview picture

The Mp4Plugin only looks for `ftyp`, so these files were never found. Here
the hit is a bare atom type, which also appears in plenty of non-video data,
so a candidate is kept only when the whole structure holds:

  * the top-level atoms walk cleanly from the file start, through the source
    (not only the scan block), and include both `moov` and `mdat`;
  * `moov` starts with `mvhd` (or a compressed `cmov`) and has tracks;
  * the index's first chunk offset points inside that `mdat` (otherwise the
    file is kept but marked as needing repair).

The bytes before the hit are checked for leading atoms (`ftyp` with a brand
the Mp4Plugin does not list, `wide`, `pnot`, `PICT`) so the file starts where
it really starts. The whole file is claimed: the atoms and JPEG frames inside
it are not reported again.
"""

from __future__ import annotations

from ._bmff import (
    TOP_LEVEL_ATOMS,
    chunks_point_into_mdat,
    find_leading_start,
    moov_looks_valid,
    view_around,
    walk_top_level,
)
from ._source_view import ReadAt
from .base_plugin import REJECT, BaseCarverPlugin, Measurement
from .mp4_plugin import brand_extension

_WIDE = b"\x00\x00\x00\x08wide"
_PNOT = b"\x00\x00\x00\x14pnot"
_LOOK_BACK = 64 * 1024 + 16


class QuickTimePlugin(BaseCarverPlugin):
    extension = ".mov"
    category = "video"
    min_size = 4
    default_size_kb = 0
    # The legacy ".mov" table entries are already owned by Mp4Plugin.
    handled_extensions = ()

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [
            (_WIDE, None),
            (_PNOT, None),
            (b"mdat", None),
            (b"moov", None),
        ]

    def validate_mime(self, file_bytes: bytes) -> bool:
        """Cheap checks on the bytes after the hit; measure() does the rest."""
        if file_bytes.startswith(_WIDE):
            return len(file_bytes) < 16 or file_bytes[12:16] in TOP_LEVEL_ATOMS
        if file_bytes.startswith(b"moov"):
            # The first child header follows the type: size(4) + type(4).
            return len(file_bytes) < 12 or file_bytes[8:12] in (b"mvhd", b"cmov", b"rmra")
        return file_bytes.startswith((_PNOT, b"mdat"))

    def estimate_size(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
    ) -> tuple[int, int]:
        # Never reached for an accepted file: measure() sizes or rejects it.
        return 0, 0

    def measure(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
        read_at: ReadAt | None,
        abs_offset: int,
    ) -> Measurement | None:
        full_sig = data[start : start + 3] == b"\x00\x00\x00"
        size_field = 0 if full_sig else 4
        view, hit = view_around(data, start, read_at, abs_offset, _LOOK_BACK)
        if hit < size_field:
            return REJECT
        atom_rel = hit - size_field
        file_rel = find_leading_start(view, atom_rel)

        layout = walk_top_level(view, file_rel)
        if layout.to_eof or not layout.has_movie:
            return REJECT
        if not any(rel == atom_rel for _, rel, _ in layout.atoms):
            return REJECT  # the walk skipped over the hit: not a real atom
        moov = layout.first(b"moov")
        if moov is None or not moov_looks_valid(view, *moov):
            return REJECT

        chunks = chunks_point_into_mdat(view, layout, file_rel)
        if layout.truncated:
            integrity = 70
        elif chunks is False:
            integrity = 60  # index and samples disagree: needs repair
        elif chunks is None:
            integrity = 90  # compressed index: nothing to cross-check
        else:
            integrity = 100

        ext = ".mov"
        ftyp = layout.first(b"ftyp")
        if ftyp is not None:
            ext = brand_extension(view.get(ftyp[0] + 8, 4))
        return Measurement(
            size_bytes=layout.end - file_rel,
            integrity=integrity,
            claims=True,
            lead=hit - file_rel,
            ext=ext,
        )
