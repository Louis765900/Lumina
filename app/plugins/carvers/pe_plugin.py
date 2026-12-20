"""
Lumina — Windows executable (PE) carver plugin.

"MZ" is two bytes: it shows up about 16 times per megabyte of compressed
data. A hit is kept only when it leads to a real PE header::

    MZ header: u32 LE e_lfanew at 0x3C  ->  "PE\\0\\0"
    COFF header: machine, section count, optional-header size, flags
    optional header: magic 0x10B (PE32) or 0x20B (PE32+), file alignment
    section table: raw data pointer and size of each section

The file ends after the last section's raw data, or after the Authenticode
signature (security directory), whichever is further. Data appended by
installers (overlays) is not counted. 16-bit NE/LE executables and DOS
programs are not reported.

The whole file is claimed: the icons, bitmaps, AVI animations and JPEGs
stored as resources inside DLLs are not reported as separate files.
"""

from __future__ import annotations

import struct

from ._source_view import ReadAt, SourceView
from .base_plugin import REJECT, BaseCarverPlugin, Measurement

_MACHINES = frozenset({0x014C, 0x8664, 0x0200, 0x01C0, 0x01C4, 0xAA64, 0x0166, 0x01F0, 0x01A2})
_MAX_PE = 1024 * 1024 * 1024
_FLAG_DLL = 0x2000
_SUBSYSTEM_NATIVE = 1


def _e_lfanew(b: bytes) -> int | None:
    if len(b) < 0x40 or b[:2] != b"MZ":
        return None
    off = int(struct.unpack_from("<I", b, 0x3C)[0])
    return off if 0x40 <= off <= 0x10000 and off % 4 == 0 else None


def parse_pe(view: SourceView) -> tuple[int, str] | None:
    """Return (size_bytes, extension) of a PE file at relative offset 0."""
    off = _e_lfanew(view.get(0, 0x40))
    if off is None:
        return None
    coff = view.get(off, 24)
    if len(coff) < 24 or coff[:4] != b"PE\x00\x00":
        return None
    machine, nsec, _ts, sym_ptr, nsym, opt_size, flags = struct.unpack_from("<HHIIIHH", coff, 4)
    if machine not in _MACHINES or not 1 <= nsec <= 96 or not 0x60 <= opt_size <= 0x400:
        return None
    opt = view.get(off + 24, opt_size)
    if len(opt) < opt_size:
        return None
    magic = struct.unpack_from("<H", opt)[0]
    if magic == 0x10B:
        dirs_at, count_at = 96, 92
    elif magic == 0x20B:
        dirs_at, count_at = 112, 108
    else:
        return None
    (file_align,) = struct.unpack_from("<I", opt, 36)
    (headers_size,) = struct.unpack_from("<I", opt, 60)
    (subsystem,) = struct.unpack_from("<H", opt, 68)
    if file_align < 32 or file_align > 0x10000 or file_align & (file_align - 1):
        return None

    end = headers_size
    table = view.get(off + 24 + opt_size, 40 * nsec)
    if len(table) < 40 * nsec:
        return None
    for i in range(nsec):
        raw_size, raw_ptr = struct.unpack_from("<II", table, 40 * i + 16)
        if raw_size and raw_ptr:
            if raw_ptr + raw_size > _MAX_PE:
                return None
            end = max(end, raw_ptr + raw_size)

    count = struct.unpack_from("<I", opt, count_at)[0]
    if count > 4 and len(opt) >= dirs_at + 8 * 5:
        sec_off, sec_len = struct.unpack_from("<II", opt, dirs_at + 8 * 4)
        if sec_len and sec_off >= end - file_align and sec_off + sec_len <= _MAX_PE:
            end = max(end, sec_off + sec_len)
    if sym_ptr and nsym and sym_ptr + nsym * 18 <= _MAX_PE:
        end = max(end, sym_ptr + nsym * 18)

    if flags & _FLAG_DLL:
        ext = ".dll"
    elif subsystem == _SUBSYSTEM_NATIVE:
        ext = ".sys"
    else:
        ext = ".exe"
    return end, ext


class PePlugin(BaseCarverPlugin):
    extension = ".exe"
    category = "other"
    min_size = 0x40
    default_size_kb = 1024
    handled_extensions = (".exe", ".dll", ".sys")

    @property
    def signatures(self) -> list[tuple[bytes, bytes | None]]:
        return [(b"MZ", None)]

    def validate_mime(self, file_bytes: bytes) -> bool:
        off = _e_lfanew(file_bytes)
        if off is None:
            return False
        if off + 4 <= len(file_bytes):
            return file_bytes[off : off + 4] == b"PE\x00\x00"
        return True  # PE header past the window: measure() checks it

    def measure(
        self,
        data: bytes,
        start: int,
        footer: bytes | None,
        read_at: ReadAt | None,
        abs_offset: int,
    ) -> Measurement | None:
        view = SourceView(data, start, read_at, abs_offset)
        parsed = parse_pe(view)
        if parsed is None:
            return REJECT
        size, ext = parsed
        if not view.get(size - 1, 1):
            # Sections run past what can be read: truncated or fragmented.
            return Measurement(size, 60, claims=False, ext=ext)
        return Measurement(size, 100, claims=True, ext=ext)
