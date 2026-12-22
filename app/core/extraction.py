"""
Lumina - reading a recovered file back from its source.

Shared by the results screen and the CLI so both extract files the same way:

  * Files found through a filesystem (MFT, FAT, exFAT, ...) are read run by
    run from their ``data_runs``: fragmented files come out whole.
  * A run that starts at -1 is a hole of a sparse file: zeros, not read.
  * Files macOS had compressed (``decmpfs``) are unpacked on the way out.
  * Carved files are read from ``offset`` for ``size_kb`` KiB.
  * The output is cut to ``size_bytes`` when the exact size is known.
  * Every read is widened to whole 512-byte sectors: Windows raw devices
    (``\\\\.\\PhysicalDriveN``, ``\\\\.\\E:``) refuse unaligned reads.
  * Files keep the folder they had on the disk when the filesystem gave it,
    and never overwrite each other.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

from app.core.apple_compression import CompressionError, iter_unpacked
from app.core.fs_parser import read_aligned

_CARVED_SOURCES = frozenset({"", "carver", "native_carver"})
_UNSAFE_CHARS = frozenset('<>:"/\\|?*')
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def plan_reads(info: dict) -> tuple[list[tuple[int, int]], int]:
    """
    Where the bytes of a recovered file are: ``([(offset, length), ...],
    expected_size)``. The ranges are read in order and concatenated.
    """
    raw_size = max(0, int(info.get("size_kb") or 0) * 1024)
    exact = max(0, int(info.get("size_bytes") or 0))
    runs = [
        (int(start), int(length))
        for start, length in (info.get("data_runs") or ())
        if int(length) > 0 and int(start) >= -1
    ]
    if runs and info.get("decmpfs"):
        return runs, exact  # packed bytes, and the size once unpacked
    if runs and str(info.get("source") or "") not in _CARVED_SOURCES:
        covered = sum(length for _, length in runs)
        wanted = exact or raw_size or covered
        keep = min(wanted, covered)
        ranges: list[tuple[int, int]] = []
        left = keep
        for start, length in runs:
            if left <= 0:
                break
            take = min(length, left)
            ranges.append((start, take))
            left -= take
        return ranges, keep

    offset = max(0, int(info.get("offset") or 0))
    # Reads stay in whole KiB as before; the output is cut to the exact size
    # when the carver measured it.
    keep = exact if 0 < exact <= raw_size else raw_size
    return ([(offset, keep)] if keep else []), keep


def iter_file_bytes(
    fd: int, ranges: list[tuple[int, int]], chunk_size: int = 1 << 20
) -> Iterator[bytes]:
    """Yield the bytes of *ranges* in order. Stops early if the source ends."""
    for start, length in ranges:
        if start < 0:
            for left in range(length, 0, -chunk_size):
                yield bytes(min(chunk_size, left))
            continue
        pos, end = start, start + length
        while pos < end:
            want = min(chunk_size, end - pos)
            data = read_aligned(fd, pos, want)
            if not data:
                return
            yield data
            pos += len(data)
            if len(data) < want:
                return


def _read_ranges(fd: int, ranges: list[tuple[int, int]], offset: int, length: int) -> bytes:
    """*length* bytes at *offset* of the data that *ranges* make up."""
    wanted: list[tuple[int, int]] = []
    pos = 0
    for start, size in ranges:
        a, b = max(offset, pos), min(offset + length, pos + size)
        if a < b:
            wanted.append((start + a - pos if start >= 0 else -1, b - a))
        pos += size
    return b"".join(iter_file_bytes(fd, wanted))


def iter_recovered(fd: int, info: dict, chunk_size: int = 1 << 20) -> Iterator[bytes]:
    """
    Yield the contents of a recovered file. Stops early if the source ends, and
    raises OSError if it cannot be read or unpacked.
    """
    ranges, keep = plan_reads(info)
    kind = info.get("decmpfs")
    if not kind:
        yield from iter_file_bytes(fd, ranges, chunk_size)
        return
    try:
        yield from iter_unpacked(int(kind), lambda at, n: _read_ranges(fd, ranges, at, n), keep)
    except CompressionError as exc:
        raise OSError(f"fichier compressé endommagé ({exc})") from exc


def _safe_component(part: str) -> str:
    cleaned = "".join("_" if ch in _UNSAFE_CHARS or ord(ch) < 0x20 else ch for ch in part).strip(
        " ."
    )
    if not cleaned:
        return ""
    stem = cleaned.split(".", 1)[0].upper()
    if stem in _RESERVED_NAMES:
        cleaned = "_" + cleaned
    return cleaned[:200]


def recovery_relpath(info: dict, keep_folders: bool = True) -> str:
    """
    Relative path a recovered file is written to. Files found through a
    filesystem keep their original folders (from ``mft_path``); carved files
    go to the top of the destination.
    """
    name = _safe_component(str(info.get("name") or "")) or "recovered.bin"
    source = str(info.get("source") or "")
    folder_parts: list[str] = []
    mft_path = str(info.get("mft_path") or "")
    if keep_folders and mft_path and source not in _CARVED_SOURCES:
        parts = mft_path.replace("\\", "/").split("/")[:-1]
        folder_parts = [p for p in (_safe_component(x) for x in parts) if p]
    return os.path.join(*folder_parts, name) if folder_parts else name


def unique_path(path: str) -> str:
    """*path*, or ``name (2).ext``, ``name (3).ext``... if it already exists."""
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{root} ({n}){ext}"):
        n += 1
    return f"{root} ({n}){ext}"
