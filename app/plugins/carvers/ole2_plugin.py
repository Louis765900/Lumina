"""
Lumina — OLE2 / Compound File carver plugin (.doc, .xls, .ppt, .msg, .msi,
Thumbs.db, .vsd).

A compound file is a small FAT file system of its own: a 512-byte header,
then sectors of 512 (version 3) or 4096 bytes (version 4). The header lists
the sectors holding the FAT (109 in the header, the rest in a DIFAT chain).
The file ends after the last sector the FAT marks as used, so the size is
exact. The header checks (byte order FFFE, sector shifts, mini-stream
cut-off) and the FAT marking its own sectors as FATSECT rule out chance
matches.

The extension comes from the stream names of the directory (WordDocument,
Workbook, PowerPoint Document, Catalog for Thumbs.db…).

The whole file is claimed: pictures inside Word/PowerPoint documents and
the thumbnails cached in Windows' Thumbs.db files are not reported as
separate JPEGs (the documents themselves keep them).
"""

from __future__ import annotations

import struct

from ._source_view import ReadAt, SourceView
from .base_plugin import REJECT, BaseCarverPlugin, Measurement

_SIG = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_FREE = 0xFFFFFFFF
_END = 0xFFFFFFFE
_FATSECT = 0xFFFFFFFD
_MAX_FAT_SECTORS = 32768
_MAX_DIR_SECTORS = 64

_CLSID_EXT = {
    bytes.fromhex("84100C0000000000C000000000000046"): ".msi",
    bytes.fromhex("86100C0000000000C000000000000046"): ".msp",
    bytes.fromhex("82100C0000000000C000000000000046"): ".mst",
}


def _header(b: bytes) -> tuple[int, int, int, int, int] | None:
    """Return (sector_size, n_fat, dir_start, dif_start, n_dif) or None."""
    if len(b) < 512 or b[:8] != _SIG:
        return None
    major, order, shift, mini_shift = struct.unpack_from("<HHHH", b, 0x1A)
    if order != 0xFFFE or mini_shift != 6 or (major, shift) not in ((3, 9), (4, 12)):
        return None
    if b[0x22:0x28] != bytes(6):
        return None
    n_fat, dir_start, _txn, cutoff = struct.unpack_from("<IIII", b, 0x2C)
    dif_start, n_dif = struct.unpack_from("<II", b, 0x44)
    if cutoff != 4096 or not 1 <= n_fat <= _MAX_FAT_SECTORS:
        return None
    return 1 << shift, n_fat, dir_start, dif_start, n_dif


def _ext_from_names(names: list[str], clsid: bytes) -> str:
    if clsid in _CLSID_EXT:
        return _CLSID_EXT[clsid]
    found = set(names)
    if "WordDocument" in found:
        return ".doc"
    if "Workbook" in found or "Book" in found:
        return ".xls"
    if "PowerPoint Document" in found:
        return ".ppt"
    if "Catalog" in found:
        return ".db"  # Windows Thumbs.db
    if "VisioDocument" in found:
        return ".vsd"
    if any(n.startswith("__substg1.0_") or n.startswith("__properties_version1.0") for n in found):
        return ".msg"
    return ".ole"


class Ole2Plugin(BaseCarverPlugin):
    extension = ".doc"
    category = "document"
    min_size = 512
    default_size_kb = 256
    handled_extensions = (
        ".doc",
        ".xls",
        ".ppt",
        ".msg",
        ".msi",
        ".msp",
        ".mst",
        ".db",
        ".vsd",
        ".ole",
    )

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [(_SIG, None)]

    def validate_mime(self, file_bytes: bytes) -> bool:
        return _header(file_bytes) is not None

    def measure(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
        read_at: ReadAt | None,
        abs_offset: int,
    ) -> Measurement | None:
        view = SourceView(data, start, read_at, abs_offset)
        head = view.get(0, 512)
        parsed = _header(head)
        if parsed is None:
            return REJECT
        ssz, n_fat, dir_start, dif_start, n_dif = parsed
        per = ssz // 4

        def sector(sid: int) -> bytes:
            return view.get((sid + 1) * ssz, ssz)

        # FAT sector ids: 109 in the header, the rest through the DIFAT chain.
        fat_sids = list(struct.unpack_from("<109I", head, 0x4C))[: min(n_fat, 109)]
        sid, hops = dif_start, 0
        while len(fat_sids) < n_fat and sid < _FATSECT and hops <= n_dif:
            block = sector(sid)
            if len(block) < ssz:
                break
            ids = struct.unpack_from(f"<{per}I", block)
            fat_sids.extend(ids[: per - 1])
            sid, hops = ids[-1], hops + 1
        fat_sids = fat_sids[:n_fat]
        if not fat_sids or any(s >= _FATSECT for s in fat_sids):
            return REJECT

        fat_blocks: list[bytes] = []
        last_used = -1
        for k, s in enumerate(fat_sids):
            block = sector(s)
            if len(block) < ssz:
                break
            fat_blocks.append(block)
            stripped = len(block.rstrip(b"\xff"))
            if stripped:
                last_used = k * per + (stripped + 3) // 4 - 1
        if not fat_blocks or last_used < 0:
            return REJECT

        def fat(i: int) -> int:
            k, j = divmod(i, per)
            if k >= len(fat_blocks):
                return _FREE
            return int(struct.unpack_from("<I", fat_blocks[k], 4 * j)[0])

        # The FAT marks its own sectors as FATSECT: random data never does.
        if any(fat(s) != _FATSECT for s in fat_sids[: len(fat_blocks)]):
            return REJECT

        names: list[str] = []
        clsid = b""
        sid, seen = dir_start, 0
        while sid < _FATSECT and seen < _MAX_DIR_SECTORS:
            block = sector(sid)
            if len(block) < ssz:
                break
            for e in range(0, ssz, 128):
                name_len = struct.unpack_from("<H", block, e + 0x40)[0]
                if 2 <= name_len <= 64:
                    names.append(block[e : e + name_len - 2].decode("utf-16-le", "replace"))
                if seen == 0 and e == 0:
                    clsid = block[0x50:0x60]
            sid, seen = fat(sid), seen + 1
        if not names or names[0] not in ("Root Entry", "R"):
            return REJECT

        size = (last_used + 2) * ssz
        ext = _ext_from_names(names, clsid)
        complete = len(fat_blocks) == len(fat_sids) and bool(view.get(size - 1, 1))
        if not complete:
            return Measurement(size, 60, claims=False, ext=ext)
        return Measurement(size, 100, claims=True, ext=ext)
