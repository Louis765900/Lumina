"""
Lumina - NTFS File System Parser
Reads the MFT (Master File Table) to recover deleted files with their
original filename and directory path.

Supports:
  * Physical drives  (\\\\.\\PhysicalDriveX) — parses MBR or GPT to locate
    the first NTFS partition, then reads its BPB.
  * Logical volumes  (\\\\.\\C:) — reads the BPB directly at byte offset 0.

Contract with ScanWorker (CLAUDE.md rule):
  The caller opens the file descriptor with os.open() and passes it here.
  This module only calls os.lseek() / os.read() on that fd.
  It never opens or closes a file descriptor of its own.
"""

from __future__ import annotations

import logging
import os
import struct
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

# ── Logger ────────────────────────────────────────────────────────────────────
_log = logging.getLogger("lumina.recovery")

# Raw devices are read in whole sectors.
_SECTOR = 512


def read_aligned(fd: int, offset: int, size: int) -> bytes:
    """
    Read *size* bytes at *offset*, widened to whole sectors and trimmed back.
    A short result means the source ended.

    *fd* is normally a file descriptor. An object with a
    ``read_at(offset, length) -> bytes`` method is accepted too: the disk
    imager passes one to find the files of a disk it is copying.
    """
    if size <= 0 or offset < 0:
        return b""
    aligned = offset - (offset % _SECTOR)
    length = -(-(offset + size - aligned) // _SECTOR) * _SECTOR
    if not isinstance(fd, int):
        # A source object (the imager's view of a disk being copied).
        skip = offset - aligned
        return bytes(fd.read_at(aligned, length))[skip : skip + size]
    os.lseek(fd, aligned, os.SEEK_SET)
    parts: list[bytes] = []
    got = 0
    while got < length:
        chunk = os.read(fd, length - got)
        if not chunk:
            break
        parts.append(chunk)
        got += len(chunk)
    skip = offset - aligned
    return b"".join(parts)[skip : skip + size]


_pread = read_aligned

# ── NTFS constants ─────────────────────────────────────────────────────────────
_MFT_ENTRY_SIZE = 1024
# 100-ns ticks between Windows epoch (1601-01-01) and Unix epoch (1970-01-01)
_FILETIME_EPOCH = 116_444_736_000_000_000

# Well-known MFT entry indices
_IDX_ROOT = 5  # Root directory ($.)  — parent of all top-level items
_IDX_MAX_SYSTEM = 11  # Indices 0-11 are NTFS metadata files; skip them

# MFT entry flags
_FLAG_IN_USE = 0x01
_FLAG_DIR = 0x02

# Attribute type IDs we care about
_ATTR_STANDARD_INFO = 0x10
_ATTR_FILE_NAME = 0x30
_ATTR_DATA = 0x80
_ATTR_END = 0xFFFF_FFFF

# Batch size for MFT reads (entries per syscall -- 64 * 1024 = 64 KB)
_BATCH = 64

# GPT basic-data-partition type GUID (little-endian encoding)
# {EBD0A0A2-B9E5-4433-87C0-68B6B72699C7}
_GPT_BASIC_DATA_GUID = bytes(
    [
        0xA2,
        0xA0,
        0xD0,
        0xEB,  # EBD0A0A2  (LE)
        0xE5,
        0xB9,  # B9E5      (LE)
        0x33,
        0x44,  # 4433      (LE)
        0x87,
        0xC0,  # 87C0      (BE — unchanged)
        0x68,
        0xB6,
        0xB7,
        0x26,
        0x99,
        0xC7,
    ]
)


# ── Data structures ────────────────────────────────────────────────────────────


@dataclass
class BootSector:
    bytes_per_sector: int
    sectors_per_cluster: int
    cluster_size: int  # = bytes_per_sector * sectors_per_cluster
    mft_start_byte: int  # Absolute byte offset of $MFT on device
    total_sectors: int
    partition_offset: int  # Byte offset of this NTFS volume on device (0 for logical vols)


@dataclass
class DataRun:
    start_cluster: int  # Absolute LCN
    length_clusters: int


@dataclass
class _MFTEntry:
    index: int
    flags: int
    is_deleted: bool
    name: str
    parent_index: int
    size_bytes: int
    created: datetime | None
    modified: datetime | None
    data_runs: list[DataRun] = field(default_factory=list)
    resident_data: bytes | None = None


# ── Pure helpers ───────────────────────────────────────────────────────────────


def _filetime_to_dt(filetime: int) -> datetime | None:
    if filetime == 0:
        return None
    try:
        ts = (filetime - _FILETIME_EPOCH) / 10_000_000
        return datetime.fromtimestamp(ts, tz=UTC)
    except (OSError, OverflowError, ValueError):
        return None


def _decode_data_runs(run_list: bytes) -> list[DataRun]:
    """
    Decode the NTFS data-run list (compact VCN→LCN encoding).
    Each run starts with a header byte:
      high nibble = number of bytes for the signed LCN offset
      low  nibble = number of bytes for the unsigned length
    A 0x00 byte terminates the list.
    """
    runs: list[DataRun] = []
    pos = 0
    current_lcn = 0
    while pos < len(run_list):
        header = run_list[pos]
        if header == 0:
            break
        pos += 1
        len_sz = header & 0x0F
        offset_sz = (header >> 4) & 0x0F
        if len_sz == 0 or pos + len_sz + offset_sz > len(run_list):
            break
        length = int.from_bytes(run_list[pos : pos + len_sz], "little", signed=False)
        pos += len_sz
        if offset_sz:
            delta = int.from_bytes(run_list[pos : pos + offset_sz], "little", signed=True)
            current_lcn += delta
            pos += offset_sz
        if length > 0 and current_lcn >= 0:
            runs.append(DataRun(start_cluster=current_lcn, length_clusters=length))
    return runs


def _resolve_path(entry: _MFTEntry, dir_cache: dict[int, tuple[str, int]]) -> str:
    """Walk parent_index chain up to root; return '/dir/subdir/filename'."""
    parts: list[str] = [entry.name]
    visited: set[int] = {entry.index}
    cur = entry.parent_index
    for _ in range(32):  # depth cap — no infinite loops
        if cur in (_IDX_ROOT, 5):
            break
        if cur in visited:
            parts.append("[cycle]")
            break
        visited.add(cur)
        if cur not in dir_cache:
            parts.append("[orphan]")
            break
        dir_name, parent = dir_cache[cur]
        parts.append(dir_name)
        cur = parent
    parts.reverse()
    return "/" + "/".join(parts)


def _file_ext(filename: str) -> str:
    dot = filename.rfind(".")
    if 0 < dot < len(filename) - 1:
        return filename[dot:]
    return ""


def _runs_to_byte_ranges(
    runs: list[DataRun],
    boot: BootSector,
) -> list[tuple[int, int]]:
    """Convert NTFS data runs (clusters) to absolute (byte_offset, byte_length) tuples."""
    return [
        (
            boot.partition_offset + r.start_cluster * boot.cluster_size,
            r.length_clusters * boot.cluster_size,
        )
        for r in runs
        if r.length_clusters > 0 and r.start_cluster >= 0
    ]


# ── BaseFSParser ───────────────────────────────────────────────────────────────


class BaseFSParser(ABC):
    """
    Abstract contract for filesystem-level metadata parsers (NTFS today; ext4 /
    APFS in the future).

    Lifecycle (owned by ScanWorker):
        1. ScanWorker opens raw_device → fd
        2. Iterates FS_PARSERS; for each class, constructs `parser(raw_device, fd)`
           then calls `parser.probe()`. First parser returning True wins.
        3. ScanWorker calls `parser.enumerate_files(stop_flag, progress_cb,
           file_found_cb)` to harvest filesystem-level metadata.
        4. ScanWorker closes fd.

    Silent fallback contract: every failure path in probe() / enumerate_files()
    MUST return False / 0 without raising. Corrupt signatures, missing tables,
    truncated reads, OSError on the raw device — all are treated as "this FS
    doesn't apply" and the pipeline falls through to signature carving.

    Each file_found_cb dict should include:
        source="mft" (or equivalent), fs=self.name, data_runs=[(start, len), ...]
    so ScanWorker can index these ranges and dedup the subsequent carving pass.
    """

    name: str = "UNKNOWN"

    def __init__(self, raw_device: str, fd: int, base_offset: int = 0) -> None:
        self._device = raw_device
        self._fd = fd
        # Byte offset of the volume inside the device. Every read is shifted
        # by it, so a parser sees its volume as starting at 0 and the offsets
        # it emits are volume-relative (VolumeSet makes them absolute).
        self._base = max(0, int(base_offset))

    @abstractmethod
    def probe(self) -> bool:
        """Return True iff this parser's filesystem is present on the device."""

    @abstractmethod
    def enumerate_files(
        self,
        stop_flag: Callable[[], bool],
        progress_cb: Callable[[int], None],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        """Emit filesystem-level file dicts via file_found_cb. Return the count."""

    # ── Low-level I/O ─────────────────────────────────────────────────────────

    def _read_raw(self, offset: int, size: int) -> bytes:
        """
        Read *size* bytes at volume-relative *offset*.

        Windows raw devices (PhysicalDriveN, drive letters) refuse
        reads that are not sector-aligned, so the request is widened to whole
        512-byte sectors and the extra bytes are cut off. Partial reads are
        retried until the source ends; a short result means end of source.
        """
        return _pread(self._fd, self._base + offset, size)


# ── NTFSParser ─────────────────────────────────────────────────────────────────


class NTFSParser(BaseFSParser):
    """
    Reads a raw device (fd already opened by ScanWorker) and extracts
    deleted NTFS files via the Master File Table.

    Typical use via the generic FS pipeline:
        parser = NTFSParser(raw_dev, fd)
        if parser.probe():
            count = parser.enumerate_files(stop_flag, progress_cb, file_found_cb)
    """

    name = "NTFS"

    def __init__(self, raw_device: str, fd: int, base_offset: int = 0) -> None:
        super().__init__(raw_device, fd, base_offset)
        # Whole-disk sources are split into partitions by detect_fs(); the
        # internal MBR/GPT search only remains for direct callers.
        self._is_physical = base_offset == 0 and "PHYSICALDRIVE" in raw_device.upper()
        self._boot: BootSector | None = None

    # ── BaseFSParser contract ─────────────────────────────────────────────────

    def probe(self) -> bool:
        """Cache the boot sector; return True if this device holds an NTFS volume."""
        try:
            self._boot = self.read_boot_sector()
        except Exception as exc:
            _log.debug("[NTFSParser] probe() raised %s — silent fallback.", exc)
            self._boot = None
        return self._boot is not None

    def enumerate_files(
        self,
        stop_flag: Callable[[], bool],
        progress_cb: Callable[[int], None],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        if self._boot is None:
            self._boot = self.read_boot_sector()
            if self._boot is None:
                return 0
        return self.scan_mft(self._boot, stop_flag, progress_cb, file_found_cb)

    # ── Public API ─────────────────────────────────────────────────────────────

    def read_boot_sector(self) -> BootSector | None:
        """
        Locate the NTFS boot sector and parse the BPB.
        Returns None on any failure (caller should silently fallback).
        """
        partition_offset = 0
        if self._is_physical:
            partition_offset = self._find_ntfs_partition()
            if partition_offset < 0:
                _log.warning(
                    "[NTFSParser] No NTFS partition found on %s — FileCarver fallback.",
                    self._device,
                )
                return None
        return self._parse_bpb(partition_offset)

    def scan_mft(
        self,
        boot: BootSector,
        stop_flag: Callable[[], bool],
        progress_cb: Callable[[int], None],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        """
        Two-pass MFT scan:
          Pass 1 (0-50 %): read all entries, build active-directory cache,
                           collect deleted-file entries.
          Pass 2 (50-100 %): resolve directory paths, emit file_found_cb.

        Returns the number of deleted files emitted.
        """
        total = self._get_mft_entry_count(boot)
        if total == 0:
            _log.warning("[NTFSParser] Cannot determine MFT size — aborting MFT scan.")
            return 0

        _log.info("[NTFSParser] MFT: %d entries to scan on %s.", total, self._device)

        # ── Pass 1 ────────────────────────────────────────────────────
        dir_cache: dict[int, tuple[str, int]] = {5: ("", 5)}  # root → itself
        active: list[_MFTEntry] = []  # files still present on disk
        deleted: list[_MFTEntry] = []  # files no longer in use

        for batch_start in range(0, total, _BATCH):
            if stop_flag():
                _log.info("[NTFSParser] Scan cancelled during Pass 1.")
                return len(active) + len(deleted)

            count = min(_BATCH, total - batch_start)
            offset = boot.mft_start_byte + batch_start * _MFT_ENTRY_SIZE
            try:
                raw = self._read_raw(offset, count * _MFT_ENTRY_SIZE)
            except OSError as exc:
                _log.debug("[NTFSParser] Batch read error @ entry %d: %s", batch_start, exc)
                continue

            for i in range(count):
                chunk = raw[i * _MFT_ENTRY_SIZE : (i + 1) * _MFT_ENTRY_SIZE]
                if len(chunk) < _MFT_ENTRY_SIZE:
                    break
                entry = self._parse_entry(batch_start + i, chunk)
                if entry is None:
                    continue
                is_dir = bool(entry.flags & _FLAG_DIR)
                if not entry.is_deleted:
                    if is_dir:
                        dir_cache[entry.index] = (entry.name, entry.parent_index)
                    elif entry.index > _IDX_MAX_SYSTEM:
                        active.append(entry)
                elif entry.index > _IDX_MAX_SYSTEM and not is_dir:
                    deleted.append(entry)

            pct = min(50, int((batch_start + count) * 50 / max(total, 1)))
            progress_cb(pct)

        _log.info(
            "[NTFSParser] Pass 1 done: %d dirs, %d active files, %d deleted files.",
            len(dir_cache),
            len(active),
            len(deleted),
        )

        # ── Pass 2 — emit active files first (integrity 95), then deleted (80) ──
        found = 0
        all_entries = [(e, 95) for e in active] + [(e, 80) for e in deleted]
        _log.debug("[NTFSParser] Pass 2 emitting %d MFT entries.", len(all_entries))
        for j, (entry, integrity) in enumerate(all_entries):
            if stop_flag():
                _log.debug(
                    "[NTFSParser] Pass 2 cancelled by stop flag at entry %d/%d.",
                    j,
                    len(all_entries),
                )
                break

            path = _resolve_path(entry, dir_cache)
            ext = _file_ext(entry.name)
            ftype = ext.upper().lstrip(".") if ext else "UNKNOWN"
            offset = self._runs_to_offset(entry.data_runs, boot)
            byte_runs = _runs_to_byte_ranges(entry.data_runs, boot)

            file_found_cb(
                {
                    "name": entry.name,
                    "type": ftype,
                    "offset": offset,
                    "size_kb": max(1, -(-entry.size_bytes // 1024)),
                    "size_bytes": entry.size_bytes,
                    "device": self._device,
                    "integrity": integrity,
                    "mft_path": path,
                    "source": "mft",
                    "fs": self.name,
                    "data_runs": byte_runs,
                    "deleted": entry.is_deleted,
                }
            )
            found += 1

            if j % 100 == 0:
                progress_cb(50 + min(49, int(j * 49 / max(len(all_entries), 1))))

        _log.debug("[NTFSParser] Pass 2 complete; finalizing progress.")
        progress_cb(100)
        _log.info(
            "[NTFSParser] MFT scan complete: %d active + %d deleted = %d files.",
            len(active),
            len(deleted),
            found,
        )
        return found

    # ── Partition detection ────────────────────────────────────────────────────

    def _find_ntfs_partition(self) -> int:
        """Return byte offset of the first NTFS partition, or -1."""
        try:
            sector0 = self._read_raw(0, 512)
        except OSError as exc:
            _log.warning("[NTFSParser] Cannot read sector 0: %s", exc)
            return -1

        if len(sector0) < 512 or sector0[510:512] != b"\x55\xaa":
            _log.warning("[NTFSParser] No MBR boot signature on %s.", self._device)
            return -1

        # GPT protective partition → type 0xEE in any of the 4 MBR slots
        is_gpt = any(sector0[0x1BE + i * 16 + 4] == 0xEE for i in range(4))
        return self._find_gpt() if is_gpt else self._find_mbr(sector0)

    def _find_mbr(self, sector0: bytes) -> int:
        """Scan 4 primary MBR partition entries for type 0x07 (NTFS/exFAT)."""
        for i in range(4):
            base = 0x1BE + i * 16
            if sector0[base + 4] == 0x07:
                lba = struct.unpack_from("<I", sector0, base + 8)[0]
                offset = int(lba) * 512
                _log.info("[NTFSParser] MBR slot %d: NTFS at LBA %d (offset %d B).", i, lba, offset)
                return offset
        _log.warning("[NTFSParser] No NTFS (type 07) entry found in MBR.")
        return -1

    def _find_gpt(self) -> int:
        """Parse GPT header + partition array for the first Basic Data partition."""
        try:
            hdr = self._read_raw(512, 512)  # LBA 1
        except OSError as exc:
            _log.warning("[NTFSParser] Cannot read GPT header: %s", exc)
            return -1

        if hdr[:8] != b"EFI PART":
            _log.warning("[NTFSParser] GPT signature absent.")
            return -1

        entry_lba = struct.unpack_from("<Q", hdr, 72)[0]
        entry_count = struct.unpack_from("<I", hdr, 80)[0]
        entry_size = struct.unpack_from("<I", hdr, 84)[0]  # typically 128

        for i in range(min(entry_count, 256)):
            off = entry_lba * 512 + i * entry_size
            try:
                entry = self._read_raw(off, max(entry_size, 48))
            except OSError:
                continue
            if len(entry) < 48:
                continue
            if entry[:16] == _GPT_BASIC_DATA_GUID:
                lba = struct.unpack_from("<Q", entry, 32)[0]
                offset = int(lba) * 512
                _log.info(
                    "[NTFSParser] GPT: Basic Data partition at LBA %d (offset %d B).", lba, offset
                )
                return offset

        _log.warning("[NTFSParser] No Basic Data partition found in GPT.")
        return -1

    # ── Boot sector ────────────────────────────────────────────────────────────

    def _parse_bpb(self, partition_offset: int) -> BootSector | None:
        """Parse NTFS BPB at partition_offset; return None if not NTFS."""
        try:
            data = self._read_raw(partition_offset, 512)
        except OSError as exc:
            _log.warning("[NTFSParser] Cannot read BPB at offset %d: %s", partition_offset, exc)
            return None

        if len(data) < 512 or data[3:11] != b"NTFS    ":
            _log.debug(
                "[NTFSParser] Not NTFS at offset %d (OEM=%r).",
                partition_offset,
                data[3:11] if len(data) >= 11 else b"?",
            )
            return None

        bps = struct.unpack_from("<H", data, 0x0B)[0]  # bytes per sector
        spc = data[0x0D]  # sectors per cluster
        if bps == 0 or spc == 0:
            _log.warning("[NTFSParser] Invalid BPB (BPS=%d, SPC=%d).", bps, spc)
            return None

        total_sectors = struct.unpack_from("<Q", data, 0x28)[0]
        mft_start_clus = struct.unpack_from("<Q", data, 0x30)[0]
        cluster_size = bps * spc
        mft_start_byte = partition_offset + mft_start_clus * cluster_size

        _log.info(
            "[NTFSParser] BPB OK — BPS=%d, SPC=%d, cluster=%d B, "
            "MFT @ cluster %d = byte %d, total_sectors=%d.",
            bps,
            spc,
            cluster_size,
            mft_start_clus,
            mft_start_byte,
            total_sectors,
        )
        return BootSector(
            bytes_per_sector=bps,
            sectors_per_cluster=spc,
            cluster_size=cluster_size,
            mft_start_byte=mft_start_byte,
            total_sectors=total_sectors,
            partition_offset=partition_offset,
        )

    # ── MFT helpers ────────────────────────────────────────────────────────────

    def _get_mft_entry_count(self, boot: BootSector) -> int:
        """
        Read $MFT entry (index 0) → parse its DATA attribute to get MFT size.
        Falls back to a disk-size heuristic (1 MFT entry per 1 KB of disk).
        """
        try:
            raw = self._read_raw(boot.mft_start_byte, _MFT_ENTRY_SIZE)
        except OSError:
            return 0

        if len(raw) < _MFT_ENTRY_SIZE or raw[:4] != b"FILE":
            return 0

        data = bytearray(raw)
        _apply_fixups(data)
        first_attr = struct.unpack_from("<H", data, 0x14)[0]
        pos = first_attr
        while pos + 8 <= _MFT_ENTRY_SIZE:
            atype = struct.unpack_from("<I", data, pos)[0]
            if atype == _ATTR_END:
                break
            alen = struct.unpack_from("<I", data, pos + 4)[0]
            if alen < 8 or pos + alen > _MFT_ENTRY_SIZE:
                break
            non_res = data[pos + 8]
            if atype == _ATTR_DATA and non_res:
                actual_sz = struct.unpack_from("<Q", data, pos + 0x30)[0]
                if actual_sz > 0:
                    return int(actual_sz) // _MFT_ENTRY_SIZE
            pos += alen

        # Heuristic: ~1 MFT record per 1 KB of total disk
        heuristic = (boot.total_sectors * boot.bytes_per_sector) // (1024 * 1024)
        _log.warning(
            "[NTFSParser] Could not read $MFT DATA size — heuristic: %d entries.", heuristic
        )
        return heuristic

    def _parse_entry(self, index: int, raw: bytes) -> _MFTEntry | None:
        """Parse one 1024-byte MFT record; return None if invalid or nameless."""
        if raw[:4] not in (b"FILE", b"BAAD"):
            return None
        if raw[:4] == b"BAAD":
            return None

        data = bytearray(raw)
        _apply_fixups(data)

        flags = struct.unpack_from("<H", data, 0x16)[0]
        is_deleted = not (flags & _FLAG_IN_USE)
        first_attr = struct.unpack_from("<H", data, 0x14)[0]

        name = ""
        parent_index = _IDX_ROOT
        size_bytes = 0
        created: datetime | None = None
        modified: datetime | None = None
        data_runs: list[DataRun] = []
        resident_data: bytes | None = None

        pos = first_attr
        while pos + 8 <= _MFT_ENTRY_SIZE:
            atype = struct.unpack_from("<I", data, pos)[0]
            if atype == _ATTR_END:
                break
            alen = struct.unpack_from("<I", data, pos + 4)[0]
            if alen < 8 or pos + alen > _MFT_ENTRY_SIZE:
                break

            non_res = data[pos + 8]
            attr = bytes(data[pos : pos + alen])

            # ── 0x10 Standard Information ──────────────────────────────
            if atype == _ATTR_STANDARD_INFO and not non_res:
                voff = struct.unpack_from("<H", attr, 0x14)[0]
                vlen = struct.unpack_from("<I", attr, 0x10)[0]
                if vlen >= 32 and voff + 16 <= len(attr):
                    val = attr[voff:]
                    created = _filetime_to_dt(struct.unpack_from("<Q", val, 0)[0])
                    modified = _filetime_to_dt(struct.unpack_from("<Q", val, 8)[0])

            # ── 0x30 File Name ─────────────────────────────────────────
            elif atype == _ATTR_FILE_NAME and not non_res:
                voff = struct.unpack_from("<H", attr, 0x14)[0]
                vlen = struct.unpack_from("<I", attr, 0x10)[0]
                if vlen >= 66 and voff + vlen <= len(attr):
                    val = attr[voff:]
                    parent_ref = struct.unpack_from("<Q", val, 0)[0]
                    parent_index = parent_ref & 0x0000_FFFF_FFFF_FFFF
                    namespace = val[0x41] if len(val) > 0x41 else 0
                    fname_len = val[0x40] if len(val) > 0x40 else 0
                    fname_bytes = val[0x42 : 0x42 + fname_len * 2]
                    try:
                        candidate = fname_bytes.decode("utf-16-le", errors="replace")
                        # Prefer Win32 (1) or Win32&DOS (3) over DOS-only (2) or POSIX (0)
                        if namespace in (1, 3) or not name:
                            name = candidate
                    except Exception:
                        pass
                    if not size_bytes and vlen >= 0x38:
                        size_bytes = struct.unpack_from("<Q", val, 0x30)[0]

            # ── 0x80 Data ──────────────────────────────────────────────
            elif atype == _ATTR_DATA:
                if non_res:
                    actual_sz = struct.unpack_from("<Q", attr, 0x30)[0]
                    if actual_sz:
                        size_bytes = actual_sz
                    run_off = struct.unpack_from("<H", attr, 0x20)[0]
                    data_runs = _decode_data_runs(attr[run_off:])
                else:
                    voff = struct.unpack_from("<H", attr, 0x14)[0]
                    vlen = struct.unpack_from("<I", attr, 0x10)[0]
                    resident_data = attr[voff : voff + vlen]
                    size_bytes = vlen

            pos += alen

        if not name:
            return None

        return _MFTEntry(
            index=index,
            flags=flags,
            is_deleted=is_deleted,
            name=name,
            parent_index=parent_index,
            size_bytes=size_bytes,
            created=created,
            modified=modified,
            data_runs=data_runs,
            resident_data=resident_data,
        )

    @staticmethod
    def _runs_to_offset(runs: list[DataRun], boot: BootSector) -> int:
        """Convert first data run to an absolute byte offset on the device."""
        if not runs:
            return 0
        return boot.partition_offset + runs[0].start_cluster * boot.cluster_size


# ── Module-level helpers ───────────────────────────────────────────────────────


def _apply_fixups(data: bytearray) -> bool:
    """
    Apply the NTFS Update Sequence Array (USA) to restore the last 2 bytes of
    each 512-byte sector.  Returns False if the signature check fails (which
    indicates possible data corruption — callers may still attempt to parse).
    """
    if len(data) < 8:
        return False
    usa_off = struct.unpack_from("<H", data, 4)[0]
    usa_size = struct.unpack_from("<H", data, 6)[0]
    if usa_off + usa_size * 2 > len(data):
        return False
    sig = data[usa_off : usa_off + 2]
    ok = True
    for i in range(1, usa_size):
        sector_end = i * 512 - 2
        if sector_end + 2 > len(data):
            break
        if data[sector_end : sector_end + 2] != sig:
            ok = False  # mismatch — log at caller if needed
        orig = data[usa_off + i * 2 : usa_off + i * 2 + 2]
        data[sector_end : sector_end + 2] = orig
    return ok


# ── FAT12 / FAT16 / FAT32 ──────────────────────────────────────────────────────

# First bytes expected at the start of a file, by extension. Used to tell
# whether the clusters of a deleted FAT entry still hold that file.
_MAGIC_BY_EXT: dict[str, tuple[bytes, ...]] = {
    "JPG": (b"\xff\xd8\xff",),
    "JPEG": (b"\xff\xd8\xff",),
    "JPE": (b"\xff\xd8\xff",),
    "PNG": (b"\x89PNG",),
    "GIF": (b"GIF8",),
    "BMP": (b"BM",),
    "TIF": (b"II*\x00", b"MM\x00*"),
    "TIFF": (b"II*\x00", b"MM\x00*"),
    "AVI": (b"RIFF",),
    "WAV": (b"RIFF",),
    "MPG": (b"\x00\x00\x01\xba", b"\x00\x00\x01\xb3"),
    "MPEG": (b"\x00\x00\x01\xba", b"\x00\x00\x01\xb3"),
    "VOB": (b"\x00\x00\x01\xba",),
    "WMV": (b"\x30\x26\xb2\x75",),
    "WMA": (b"\x30\x26\xb2\x75",),
    "ASF": (b"\x30\x26\xb2\x75",),
    "PDF": (b"%PDF",),
    "ZIP": (b"PK\x03\x04",),
    "DOCX": (b"PK\x03\x04",),
    "XLSX": (b"PK\x03\x04",),
    "PPTX": (b"PK\x03\x04",),
    "DOC": (b"\xd0\xcf\x11\xe0",),
    "XLS": (b"\xd0\xcf\x11\xe0",),
    "PPT": (b"\xd0\xcf\x11\xe0",),
    "MP3": (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2", b"\xff\xfa"),
}
# ISO-BMFF / QuickTime: a box size, then one of these box types.
_BMFF_EXTS = frozenset({"MP4", "MOV", "M4V", "M4A", "3GP", "3G2", "QT"})
_BMFF_BOXES = (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot")


def _magic_matches(ftype: str, head: bytes) -> bool | None:
    """True/False when *ftype* has a known header, None when it has none."""
    if ftype in _BMFF_EXTS:
        return head[4:8] in _BMFF_BOXES
    magics = _MAGIC_BY_EXT.get(ftype)
    if magics is None:
        return None
    return any(head.startswith(m) for m in magics)


def _lfn_checksum(short_name: bytes) -> int:
    """Checksum of an 11-byte 8.3 name, as stored in its long-name entries."""
    total = 0
    for byte in short_name:
        total = (((total & 1) << 7) + (total >> 1) + byte) & 0xFF
    return total


_UNSAFE_NAME_CHARS = frozenset('/\\:*?"<>|')


def _safe_name(name: str) -> str:
    """A file name that cannot leave the destination folder or break a path."""
    cleaned = "".join(
        "_" if ch in _UNSAFE_NAME_CHARS or ord(ch) < 0x20 else ch for ch in name
    ).strip()
    if cleaned in ("", ".", ".."):
        return ""
    return cleaned


def _fat_datetime(date: int, time: int) -> str | None:
    """ISO timestamp from a FAT date/time pair, or None when unset/invalid."""
    if date == 0:
        return None
    year = 1980 + (date >> 9)
    month = (date >> 5) & 0x0F
    day = date & 0x1F
    hour = time >> 11
    minute = (time >> 5) & 0x3F
    second = (time & 0x1F) * 2
    try:
        return datetime(year, month, day, hour, minute, min(second, 59)).isoformat()
    except ValueError:
        return None


class FAT32Parser(BaseFSParser):
    """
    Enumerates ALL files (active and deleted) of a FAT volume.

    This class handles FAT32; FAT16Parser reuses it for FAT12/FAT16. Layout:
      - Boot sector BPB at offset 0 of the volume.
      - FAT at reserved_sectors * bytes_per_sector.
      - FAT12/16 only: fixed root directory right after the FATs.
      - Data region (cluster 2 onwards) after that.

    Recovery rules:
      - Active files follow their cluster chain (fragmented files come out
        whole).
      - Deleted files have a zeroed chain: their clusters are assumed
        contiguous, which is how FAT allocates on a disk that is not full.
        The first cluster is checked: still free in the FAT, and holding the
        header the extension promises. If the high 16 bits of the start
        cluster were cleared on deletion, the other candidates are tried.
      - Long names are only attached when their checksum matches the short
        entry, so leftovers of older names never rename a file.
    """

    name = "FAT32"
    _SOURCE = "fat32"

    # Directory entry attribute flags
    _ATTR_LFN = 0x0F
    _ATTR_DIR = 0x10
    _ATTR_VOLUME = 0x08
    _ATTR_ARCHIVE = 0x20

    # Special first-byte values
    _ENTRY_DELETED = 0xE5
    _ENTRY_END = 0x00
    _ENTRY_KANJI_E5 = 0x05

    _FAT_WINDOW = 64 * 1024
    _FAT_CACHE_MAX = 512  # windows kept (32 MiB)
    _DELETED_DIR_MAX_CLUSTERS = 256
    _FREE_CHECK_MAX_CLUSTERS = 4096

    def __init__(self, raw_device: str, fd: int, base_offset: int = 0) -> None:
        super().__init__(raw_device, fd, base_offset)
        # Parsed BPB fields (set by probe())
        self._bytes_per_sector: int = 0
        self._cluster_size: int = 0
        self._fat_start: int = 0
        self._data_start: int = 0
        self._root_cluster: int = 0
        self._root_dir_start: int = 0
        self._root_dir_size: int = 0
        self._fat_bits: int = 32
        self._max_cluster: int = 0x0FFF_FFF6
        self._fat_cache: dict[int, bytes] = {}
        self._ready: bool = False

    # ── BaseFSParser contract ─────────────────────────────────────────────────

    def probe(self) -> bool:
        """Return True iff the volume at fd contains this FAT variant."""
        try:
            return self._parse_bpb()
        except Exception as exc:
            _log.debug("[%s] probe() raised %s — silent fallback.", type(self).__name__, exc)
            return False

    def enumerate_files(
        self,
        stop_flag: Callable[[], bool],
        progress_cb: Callable[[int], None],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        if not self._ready and not self.probe():
            return 0
        count = self._walk_dir(
            cluster=self._root_cluster,
            path_prefix="/",
            stop_flag=stop_flag,
            file_found_cb=file_found_cb,
            visited=set(),
            progress_cb=progress_cb,
        )
        progress_cb(100)
        _log.info("[%s] enumeration complete: %d files found.", self.name, count)
        return count

    # ── BPB parsing ───────────────────────────────────────────────────────────

    def _read_bpb_fields(self) -> dict | None:
        """Common BPB fields, or None when they cannot describe a FAT volume."""
        data = self._read_raw(0, 512)
        if len(data) < 90:
            return None
        bps = struct.unpack_from("<H", data, 0x0B)[0]
        spc = data[0x0D]
        fields = {
            "data": data,
            "bps": bps,
            "spc": spc,
            "reserved": struct.unpack_from("<H", data, 0x0E)[0],
            "num_fats": data[0x10],
            "root_entries": struct.unpack_from("<H", data, 0x11)[0],
            "total16": struct.unpack_from("<H", data, 0x13)[0],
            "fatsz16": struct.unpack_from("<H", data, 0x16)[0],
            "total32": struct.unpack_from("<I", data, 0x20)[0],
            "fatsz32": struct.unpack_from("<I", data, 0x24)[0],
        }
        if bps == 0 or spc == 0 or fields["num_fats"] == 0:
            _log.debug(
                "[%s] Invalid BPB fields (BPS=%d SPC=%d FATs=%d).",
                type(self).__name__,
                bps,
                spc,
                fields["num_fats"],
            )
            return None
        return fields

    def _parse_bpb(self) -> bool:
        """
        Read and validate the FAT32 BPB.  Populates instance fields.
        Returns False if the boot sector is absent or not FAT32.
        """
        f = self._read_bpb_fields()
        if f is None:
            return False
        data = f["data"]
        # Filesystem type string is at bytes 82-89 ("FAT32   ")
        if data[0x52:0x5A] != b"FAT32   ":
            _log.debug("[FAT32Parser] Not FAT32 (type string=%r).", data[0x52:0x5A])
            return False
        if f["fatsz32"] == 0:
            return False
        bps = f["bps"]
        fat_size = f["fatsz32"]
        self._bytes_per_sector = bps
        self._cluster_size = bps * f["spc"]
        self._fat_start = f["reserved"] * bps
        self._data_start = (f["reserved"] + f["num_fats"] * fat_size) * bps
        self._root_cluster = struct.unpack_from("<I", data, 0x2C)[0]
        self._root_dir_start = 0
        self._root_dir_size = 0
        self._fat_bits = 32
        self._set_max_cluster(f, fat_size, root_dir_sectors=0)
        self._fat_cache.clear()
        self._ready = True
        _log.info(
            "[FAT32Parser] BPB OK — BPS=%d, cluster=%d B, FAT@%d, data@%d, "
            "root_cluster=%d, base=%d.",
            bps,
            self._cluster_size,
            self._fat_start,
            self._data_start,
            self._root_cluster,
            self._base,
        )
        return True

    def _set_max_cluster(self, f: dict, fat_size: int, root_dir_sectors: int) -> None:
        """Highest valid cluster: from the sector count, else from the FAT size."""
        entries_in_fat = fat_size * f["bps"] * 8 // self._fat_bits
        limit = entries_in_fat - 1
        total = f["total16"] or f["total32"]
        if total:
            data_sectors = total - (f["reserved"] + f["num_fats"] * fat_size + root_dir_sectors)
            if data_sectors > 0:
                limit = min(limit, data_sectors // f["spc"] + 1)
        self._max_cluster = max(2, limit)

    # ── Cluster chain helpers ─────────────────────────────────────────────────

    def _cluster_offset(self, cluster: int) -> int:
        """Volume-relative byte offset of the first byte of *cluster*."""
        return self._data_start + (cluster - 2) * self._cluster_size

    def _eoc_min(self) -> int:
        return {12: 0xFF8, 16: 0xFFF8}.get(self._fat_bits, 0x0FFF_FFF8)

    def _fat_bytes(self, offset: int, size: int) -> bytes:
        """Bytes of the first FAT, served from cached 64 KiB windows."""
        out = b""
        while size > 0:
            win = offset // self._FAT_WINDOW
            block = self._fat_cache.get(win)
            if block is None:
                if len(self._fat_cache) >= self._FAT_CACHE_MAX:
                    self._fat_cache.clear()
                block = self._read_raw(self._fat_start + win * self._FAT_WINDOW, self._FAT_WINDOW)
                self._fat_cache[win] = block
            rel = offset - win * self._FAT_WINDOW
            piece = block[rel : rel + size]
            if not piece:
                break
            out += piece
            offset += len(piece)
            size -= len(piece)
        return out

    def _fat_entry(self, cluster: int) -> int | None:
        """Raw FAT value for *cluster*, or None when it cannot be read."""
        if cluster < 0 or cluster > self._max_cluster + 1:
            return None
        try:
            if self._fat_bits == 32:
                raw = self._fat_bytes(cluster * 4, 4)
                return struct.unpack("<I", raw)[0] & 0x0FFF_FFFF if len(raw) == 4 else None
            if self._fat_bits == 16:
                raw = self._fat_bytes(cluster * 2, 2)
                return struct.unpack("<H", raw)[0] if len(raw) == 2 else None
            raw = self._fat_bytes(cluster + cluster // 2, 2)
            if len(raw) < 2:
                return None
            val = int(struct.unpack("<H", raw)[0])
            return val >> 4 if cluster & 1 else val & 0x0FFF
        except OSError:
            return None

    def _next_cluster(self, cluster: int) -> int:
        """
        Follow one chain link. Returns the next cluster number, or the
        end-of-chain value on any error or when the chain ends.
        """
        val = self._fat_entry(cluster)
        return 0x0FFF_FFFF if val is None else int(val)

    def _is_free(self, cluster: int) -> bool:
        return self._fat_entry(cluster) == 0

    def _collect_chain(self, start_cluster: int, max_len: int | None = None) -> list[int]:
        """Ordered clusters of a chain (cycle-safe, bounded by the volume size)."""
        eoc_min = self._eoc_min()
        limit = self._max_cluster if max_len is None else max_len
        chain: list[int] = []
        seen: set[int] = set()
        cur = start_cluster
        while 2 <= cur <= self._max_cluster and cur < eoc_min and cur not in seen:
            seen.add(cur)
            chain.append(cur)
            if len(chain) >= limit:
                break
            cur = self._next_cluster(cur)
        return chain

    def _clusters_to_runs(self, clusters: list[int], size: int) -> list[tuple[int, int]]:
        """Coalesce clusters into (offset, length) runs covering *size* bytes."""
        runs: list[tuple[int, int]] = []
        left = size
        for clus in clusters:
            if left <= 0:
                break
            take = min(self._cluster_size, left)
            off = self._cluster_offset(clus)
            if runs and runs[-1][0] + runs[-1][1] == off and runs[-1][1] % self._cluster_size == 0:
                runs[-1] = (runs[-1][0], runs[-1][1] + take)
            else:
                runs.append((off, take))
            left -= take
        return runs

    # ── Directory reading ─────────────────────────────────────────────────────

    def _dir_blocks(self, cluster: int, deleted: bool) -> list[bytes]:
        """Raw bytes of a directory, cluster by cluster."""
        if cluster == 0 and self._root_dir_size:
            # FAT12/16 root directory: fixed region before the data area.
            return [self._read_raw(self._root_dir_start, self._root_dir_size)]
        # The chain of a deleted directory is gone: walk contiguous free
        # clusters as long as the previous one was full of entries.
        clusters = [cluster] if deleted else self._collect_chain(cluster)
        blocks: list[bytes] = []
        idx = 0
        while idx < len(clusters):
            clus = clusters[idx]
            try:
                raw = self._read_raw(self._cluster_offset(clus), self._cluster_size)
            except OSError as exc:
                _log.debug("[%s] Cluster %d read error: %s", self.name, clus, exc)
                raw = b""
            blocks.append(raw)
            idx += 1
            if (
                deleted
                and idx == len(clusters)
                and len(clusters) < self._DELETED_DIR_MAX_CLUSTERS
                and raw
                and not self._has_end_marker(raw)
                and self._is_free(clus + 1)
            ):
                clusters.append(clus + 1)
        return blocks

    @staticmethod
    def _has_end_marker(raw: bytes) -> bool:
        return any(raw[i] == 0 for i in range(0, len(raw) - 31, 32))

    def _looks_like_dir(self, cluster: int) -> bool:
        """A directory's first cluster starts with its '.' and '..' entries."""
        try:
            head = self._read_raw(self._cluster_offset(cluster), 64)
        except OSError:
            return False
        return (
            len(head) == 64
            and head[0:11] == b".          "
            and head[32:43] == b"..         "
            and bool(head[11] & self._ATTR_DIR)
        )

    # ── Directory walker ──────────────────────────────────────────────────────

    def _walk_dir(
        self,
        cluster: int,
        path_prefix: str,
        stop_flag: Callable[[], bool],
        file_found_cb: Callable[[dict], None],
        visited: set[int],
        progress_cb: Callable[[int], None] | None = None,
    ) -> int:
        """
        Enumerate the directory tree rooted at *cluster* (0 = FAT12/16 root).
        Emits active and deleted files via *file_found_cb*. Returns the number
        of files emitted (directories are not counted).
        """
        count = 0
        done = 0
        last_pct = 0
        # (cluster, path, entry deleted: chain gone, inside a deleted folder)
        stack: list[tuple[int, str, bool, bool]] = [(cluster, path_prefix, False, False)]
        while stack:
            if stop_flag():
                break
            clus, prefix, deleted, in_deleted = stack.pop()
            is_fixed_root = clus == 0 and bool(self._root_dir_size)
            if not is_fixed_root:
                if clus < 2 or clus > self._max_cluster or clus in visited:
                    continue
                visited.add(clus)
            blocks = self._dir_blocks(clus, deleted)
            count += self._parse_entries(
                blocks, prefix, stop_flag, file_found_cb, stack, visited, deleted or in_deleted
            )
            done += 1
            if progress_cb is not None:
                pct = min(99, done * 100 // (done + len(stack) + 1))
                if pct > last_pct:
                    last_pct = pct
                    progress_cb(pct)
        return count

    def _parse_entries(
        self,
        blocks: list[bytes],
        path_prefix: str,
        stop_flag: Callable[[], bool],
        file_found_cb: Callable[[dict], None],
        stack: list[tuple[int, str, bool, bool]],
        visited: set[int],
        in_deleted: bool = False,
    ) -> int:
        count = 0
        lfn: list[tuple[int, int, str]] = []  # (ordinal, checksum, text) in disk order
        subdirs: list[tuple[int, str, bool, bool]] = []
        ended = False
        for raw in blocks:
            if ended:
                break
            for i in range(0, len(raw) - 31, 32):
                if stop_flag():
                    return count
                entry = raw[i : i + 32]
                first = entry[0]
                attr = entry[0x0B]

                if first == self._ENTRY_END:
                    ended = True
                    break

                if attr == self._ATTR_LFN:
                    chars = entry[0x01:0x0B] + entry[0x0E:0x1A] + entry[0x1C:0x20]
                    text = chars.decode("utf-16-le", errors="replace")
                    end = text.find("\x00")
                    if end >= 0:
                        text = text[:end]
                    lfn.append((first, entry[0x0D], text.rstrip("\uffff")))
                    continue

                fragments, lfn = lfn, []
                if attr & self._ATTR_VOLUME and not attr & self._ATTR_DIR:
                    continue
                if entry[0:1] == b"." and attr & self._ATTR_DIR:
                    continue  # "." and ".."

                is_deleted = first == self._ENTRY_DELETED
                short = bytearray(entry[0:11])
                if first == self._ENTRY_KANJI_E5:
                    short[0] = 0xE5
                name = self._resolve_name(short, fragments, is_deleted, entry[0x0C])
                if not name:
                    continue

                hi = struct.unpack_from("<H", entry, 0x14)[0]
                lo = struct.unpack_from("<H", entry, 0x1A)[0]
                start_cluster = ((hi << 16) | lo) if self._fat_bits == 32 else lo

                if attr & self._ATTR_DIR:
                    if 2 <= start_cluster <= self._max_cluster and start_cluster not in visited:
                        if is_deleted and not (
                            self._is_free(start_cluster) and self._looks_like_dir(start_cluster)
                        ):
                            continue  # reused since: walking it would invent files
                        child = path_prefix.rstrip("/") + "/" + name + "/"
                        subdirs.append((start_cluster, child, is_deleted, in_deleted))
                    continue

                info = self._file_info(entry, name, path_prefix, start_cluster, hi, is_deleted)
                if info is not None:
                    if in_deleted:
                        info["deleted"] = True  # its folder is gone, so is the file
                    file_found_cb(info)
                    count += 1

        # Visit subdirectories in disk order.
        stack.extend(reversed(subdirs))
        return count

    def _resolve_name(
        self,
        short: bytearray,
        fragments: list[tuple[int, int, str]],
        is_deleted: bool,
        case_flags: int = 0,
    ) -> str:
        """Long name when its checksum matches the 8.3 entry, else the 8.3 name."""
        long_name = ""
        if fragments:
            checksums = {c for _, c, _ in fragments}
            if len(checksums) == 1:
                checksum = checksums.pop()
                text = "".join(t for _, _, t in reversed(fragments))
                if is_deleted:
                    # The first byte was overwritten by 0xE5. Exactly one byte
                    # value makes the checksum match; the long name is kept
                    # only if that byte is the short form of its first letter.
                    byte = next(
                        b
                        for b in range(256)
                        if _lfn_checksum(bytes([b]) + bytes(short[1:])) == checksum
                    )
                    if self._short_first_char_fits(byte, text):
                        short[0] = byte
                        long_name = text
                elif _lfn_checksum(bytes(short)) == checksum:
                    long_name = text
        if long_name.strip():
            return _safe_name(long_name)

        stem_raw = bytes(short[0:8])
        if is_deleted and stem_raw[0:1] == b"\xe5":
            stem_raw = b"_" + stem_raw[1:]
        stem = stem_raw.rstrip(b" ").decode("cp850", errors="replace")
        ext3 = bytes(short[8:11]).rstrip(b" ").decode("cp850", errors="replace")
        # Windows NT keeps all-lowercase 8.3 names as flags instead of an LFN.
        if case_flags & 0x08:
            stem = stem.lower()
        if case_flags & 0x10:
            ext3 = ext3.lower()
        return _safe_name((stem + "." + ext3) if ext3 else stem)

    @staticmethod
    def _short_first_char_fits(byte: int, long_name: str) -> bool:
        """Whether *byte* can start the 8.3 alias Windows made for *long_name*."""
        if byte == ord("_"):
            return True  # characters invalid in 8.3 names become "_"
        letters = long_name.lstrip(" .")
        if not letters:
            return False
        expect = letters[0].upper()
        return any(bytes([byte]).decode(cp) == expect for cp in ("cp850", "cp437"))

    # ── File records ──────────────────────────────────────────────────────────

    def _file_info(
        self,
        entry: bytes,
        name: str,
        path_prefix: str,
        start_cluster: int,
        hi: int,
        is_deleted: bool,
    ) -> dict | None:
        file_size = struct.unpack_from("<I", entry, 0x1C)[0]
        if file_size == 0 or not 2 <= start_cluster <= self._max_cluster:
            return None  # nothing to recover

        dot = name.rfind(".")
        ftype = name[dot + 1 :].upper() if 0 < dot < len(name) - 1 else "UNKNOWN"
        needed = -(-file_size // self._cluster_size)

        if is_deleted:
            start_cluster, integrity = self._locate_deleted(start_cluster, hi, ftype, needed)
            last = min(self._max_cluster, start_cluster + needed - 1)
            clusters = list(range(start_cluster, last + 1))
        else:
            clusters = self._collect_chain(start_cluster, max_len=needed)
            integrity = 85
            if len(clusters) < needed:
                # Broken chain: assume the rest follows contiguously.
                nxt = (clusters[-1] if clusters else start_cluster - 1) + 1
                last = min(self._max_cluster, nxt + needed - len(clusters) - 1)
                clusters += list(range(nxt, last + 1))
                integrity = 60

        runs = self._clusters_to_runs(clusters, file_size)
        if not runs:
            return None

        info: dict = {
            "name": name,
            "type": ftype,
            "offset": runs[0][0],
            "size_kb": max(1, -(-file_size // 1024)),
            "size_bytes": file_size,
            "device": self._device,
            "integrity": integrity,
            "mft_path": path_prefix + name,
            "source": self._SOURCE,
            "fs": self.name,
            "data_runs": runs,
        }
        if is_deleted:
            info["deleted"] = True
        modified = _fat_datetime(
            struct.unpack_from("<H", entry, 0x18)[0], struct.unpack_from("<H", entry, 0x16)[0]
        )
        if modified:
            info["modified"] = modified
        return info

    def _head(self, cluster: int) -> bytes:
        try:
            return self._read_raw(self._cluster_offset(cluster), 16)
        except OSError:
            return b""

    def _locate_deleted(
        self, start_cluster: int, hi: int, ftype: str, needed: int
    ) -> tuple[int, int]:
        """
        Pick the first cluster of a deleted file and score it.

        70: plausible, nothing to check against; 80: header confirmed;
        40: some of its clusters were reused; 25: overwritten.
        """
        if not self._is_free(start_cluster):
            return start_cluster, 25
        verdict = _magic_matches(ftype, self._head(start_cluster))
        if verdict is False and hi == 0 and self._fat_bits == 32:
            # Some systems clear the high word of the start cluster on delete.
            for high in range(1, (self._max_cluster >> 16) + 1):
                cand = (high << 16) | start_cluster
                if cand > self._max_cluster:
                    break
                if self._is_free(cand) and _magic_matches(ftype, self._head(cand)):
                    start_cluster, verdict = cand, True
                    break
        if verdict is False:
            return start_cluster, 25
        span = min(needed, self._FREE_CHECK_MAX_CLUSTERS)
        last = min(self._max_cluster, start_cluster + span - 1)
        if any(not self._is_free(c) for c in range(start_cluster + 1, last + 1)):
            return start_cluster, 40
        return start_cluster, 80 if verdict else 70


class FAT16Parser(FAT32Parser):
    """FAT12 and FAT16 volumes (old disks, camera cards up to 2 GB)."""

    name = "FAT16"
    _SOURCE = "fat16"

    def _parse_bpb(self) -> bool:
        f = self._read_bpb_fields()
        if f is None:
            return False
        data = f["data"]
        bps, spc = f["bps"], f["spc"]
        if data[0] not in (0xEB, 0xE9) or bps not in (512, 1024, 2048, 4096):
            return False
        if spc & (spc - 1) or f["reserved"] == 0 or f["num_fats"] > 4:
            return False
        fat_size = f["fatsz16"]
        total = f["total16"] or f["total32"]
        if fat_size == 0 or f["root_entries"] == 0 or total == 0:
            return False  # FAT32 (or not FAT at all)
        root_dir_sectors = -(-(f["root_entries"] * 32) // bps)
        data_sectors = total - (f["reserved"] + f["num_fats"] * fat_size + root_dir_sectors)
        if data_sectors <= 0:
            return False
        clusters = data_sectors // spc
        if clusters >= 65525:
            return False
        self._fat_bits = 12 if clusters < 4085 else 16
        self.name = f"FAT{self._fat_bits}"
        self._SOURCE = self.name.lower()
        self._bytes_per_sector = bps
        self._cluster_size = bps * spc
        self._fat_start = f["reserved"] * bps
        self._root_dir_start = (f["reserved"] + f["num_fats"] * fat_size) * bps
        self._root_dir_size = root_dir_sectors * bps
        self._data_start = self._root_dir_start + self._root_dir_size
        self._root_cluster = 0
        self._set_max_cluster(f, fat_size, root_dir_sectors)
        self._fat_cache.clear()
        self._ready = True
        _log.info(
            "[FAT16Parser] %s BPB OK — cluster=%d B, root@%d (%d B), data@%d, base=%d.",
            self.name,
            self._cluster_size,
            self._root_dir_start,
            self._root_dir_size,
            self._data_start,
            self._base,
        )
        return True


# ── ExFATParser ────────────────────────────────────────────────────────────────


class ExFATParser(BaseFSParser):
    """
    exFAT filesystem parser.

    probe() validates the OEM signature "EXFAT   " at bytes 3-10.
    enumerate_files() walks the root Directory Entry Sets, reconstructing
    long Unicode names from primary File (0x85) + Stream Extension (0xC0) +
    File Name (0xC1) entries. Deleted entries (bit 7 cleared: 0x05/0x40/0x41)
    are emitted with reduced integrity. Cluster chains are followed via the
    FAT, or treated as contiguous when the NoFatChain flag is set.

    Reference: Microsoft exFAT Specification (revision 1.00).
    """

    name = "exFAT"

    # Directory entry types — in-use forms
    _ENTRY_BITMAP = 0x81
    _ENTRY_UPCASE = 0x82
    _ENTRY_LABEL = 0x83
    _ENTRY_FILE = 0x85  # File Directory Entry (primary)
    _ENTRY_STREAM = 0xC0  # Stream Extension (secondary)
    _ENTRY_NAME = 0xC1  # File Name (secondary)

    # FileAttributes bits
    _ATTR_DIRECTORY = 0x10

    # GeneralSecondaryFlags bits
    _SF_ALLOC_POSSIBLE = 0x01
    _SF_NO_FAT_CHAIN = 0x02

    # FAT sentinel values
    _FAT_BAD = 0xFFFFFFF7
    _FAT_EOC_THRESHOLD = 0xFFFFFFF8

    _MAX_CHAIN = 65_536

    def __init__(self, raw_device: str, fd: int, base_offset: int = 0) -> None:
        super().__init__(raw_device, fd, base_offset)
        # VBR fields populated by _parse_vbr()
        self._bytes_per_sector: int = 0
        self._sectors_per_cluster: int = 0
        self._cluster_size: int = 0
        self._cluster_heap_offset: int = 0  # bytes
        self._cluster_count: int = 0
        self._fat_offset: int = 0  # bytes
        self._fat_length: int = 0  # bytes
        self._first_cluster_root: int = 0
        self._number_of_fats: int = 0
        self._vbr_ready: bool = False

    # ── BaseFSParser contract ─────────────────────────────────────────────────

    def probe(self) -> bool:
        """Return True iff the volume is exFAT (OEM name check)."""
        try:
            data = self._read_raw(0, 16)
            if len(data) < 11:
                return False
            result = data[3:11] == b"EXFAT   "
            if result:
                _log.info("[ExFATParser] exFAT volume detected on %s.", self._device)
            return result
        except Exception as exc:
            _log.debug("[ExFATParser] probe() raised %s — silent fallback.", exc)
            return False

    def enumerate_files(
        self,
        stop_flag: Callable[[], bool],
        progress_cb: Callable[[int], None],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        try:
            if not self._parse_vbr():
                _log.info(
                    "[ExFATParser] VBR not parsable — exFAT enumeration skipped, "
                    "falling back to carving."
                )
                progress_cb(100)
                return 0
            if stop_flag():
                progress_cb(100)
                return 0
            visited: set[int] = set()
            count = self._walk_dir(
                cluster=self._first_cluster_root,
                no_fat_chain=False,
                data_length=None,
                path_prefix="/",
                stop_flag=stop_flag,
                file_found_cb=file_found_cb,
                visited=visited,
            )
            progress_cb(100)
            _log.info(
                "[ExFATParser] exFAT enumeration complete: %d files emitted.",
                count,
            )
            return count
        except Exception as exc:
            _log.debug("[ExFATParser] enumerate_files raised %s — fallback.", exc)
            progress_cb(100)
            return 0

    # ── VBR parsing ───────────────────────────────────────────────────────────

    def _parse_vbr(self) -> bool:
        """Read and validate the exFAT VBR. Caches geometry on success."""
        if self._vbr_ready:
            return True
        try:
            data = self._read_raw(0, 512)
        except OSError:
            return False
        if len(data) < 0x70:
            return False
        if data[3:11] != b"EXFAT   ":
            return False
        fat_offset_sec = struct.unpack_from("<I", data, 0x50)[0]
        fat_length_sec = struct.unpack_from("<I", data, 0x54)[0]
        heap_offset_sec = struct.unpack_from("<I", data, 0x58)[0]
        cluster_count = struct.unpack_from("<I", data, 0x5C)[0]
        first_cluster_root = struct.unpack_from("<I", data, 0x60)[0]
        bps_shift = data[0x6C]
        spc_shift = data[0x6D]
        num_fats = data[0x6E]

        # Spec ranges: BytesPerSectorShift 9..12, total cluster size <= 32 MiB
        if bps_shift < 9 or bps_shift > 12:
            return False
        if spc_shift > (25 - bps_shift):
            return False
        if num_fats not in (1, 2):
            return False
        if first_cluster_root < 2:
            return False
        if fat_offset_sec == 0 or fat_length_sec == 0 or heap_offset_sec == 0:
            return False
        if cluster_count == 0:
            return False

        bps = 1 << bps_shift
        cluster_size = bps << spc_shift
        self._bytes_per_sector = bps
        self._sectors_per_cluster = 1 << spc_shift
        self._cluster_size = cluster_size
        self._fat_offset = fat_offset_sec * bps
        self._fat_length = fat_length_sec * bps
        self._cluster_heap_offset = heap_offset_sec * bps
        self._cluster_count = cluster_count
        self._first_cluster_root = first_cluster_root
        self._number_of_fats = num_fats
        self._vbr_ready = True

        _log.info(
            "[ExFATParser] VBR OK — BPS=%d cluster=%d B heap@%d root_cluster=%d cluster_count=%d.",
            bps,
            cluster_size,
            self._cluster_heap_offset,
            first_cluster_root,
            cluster_count,
        )
        return True

    # ── Cluster chain helpers ─────────────────────────────────────────────────

    def _cluster_offset(self, cluster: int) -> int:
        """Absolute byte offset of the first byte of *cluster* on the device."""
        return self._cluster_heap_offset + (cluster - 2) * self._cluster_size

    def _next_cluster(self, cluster: int) -> int:
        """Read one FAT entry; return next cluster or 0xFFFFFFFF on error/EOC."""
        try:
            off = self._fat_offset + cluster * 4
            raw = self._read_raw(off, 4)
            if len(raw) < 4:
                return 0xFFFFFFFF
            return int(struct.unpack_from("<I", raw, 0)[0])
        except OSError:
            return 0xFFFFFFFF

    def _collect_chain(
        self,
        start: int,
        no_fat_chain: bool,
        data_length: int | None,
    ) -> list[int]:
        """Return the ordered list of clusters for a file/directory."""
        if start < 2 or start > self._cluster_count + 1:
            return []
        if no_fat_chain:
            if data_length is None or data_length <= 0:
                return [start]
            n = (data_length + self._cluster_size - 1) // self._cluster_size
            n = max(1, min(n, self._MAX_CHAIN))
            return [start + i for i in range(n)]
        chain: list[int] = []
        seen: set[int] = set()
        cur = start
        while cur >= 2 and cur < self._FAT_EOC_THRESHOLD and cur not in seen:
            if cur == self._FAT_BAD or cur > self._cluster_count + 1:
                break
            seen.add(cur)
            chain.append(cur)
            cur = self._next_cluster(cur)
            if len(chain) > self._MAX_CHAIN:
                break
        return chain

    # ── Directory walker ──────────────────────────────────────────────────────

    def _walk_dir(
        self,
        cluster: int,
        no_fat_chain: bool,
        data_length: int | None,
        path_prefix: str,
        stop_flag: Callable[[], bool],
        file_found_cb: Callable[[dict], None],
        visited: set[int],
    ) -> int:
        if cluster < 2 or cluster in visited:
            return 0
        visited.add(cluster)
        chain = self._collect_chain(cluster, no_fat_chain, data_length)
        if not chain:
            return 0

        buf = bytearray()
        for clus in chain:
            if stop_flag():
                return 0
            try:
                raw = self._read_raw(self._cluster_offset(clus), self._cluster_size)
            except OSError:
                continue
            buf.extend(raw)
        if not buf:
            return 0

        count = 0
        subdirs: list[tuple[int, bool, int, str]] = []
        i = 0
        n = len(buf) // 32
        while i < n:
            if stop_flag():
                return count
            entry = bytes(buf[i * 32 : (i + 1) * 32])
            etype = entry[0]
            if etype == 0x00:
                # End-of-directory marker (per spec, all subsequent are unused).
                break
            if etype not in (self._ENTRY_FILE, 0x05):
                # Bitmap, UpCase, Label, or other non-file entries — skip.
                i += 1
                continue

            is_deleted = etype == 0x05
            secondary_count = entry[1]
            if secondary_count < 2 or i + secondary_count >= n:
                i += 1
                continue

            file_attributes = struct.unpack_from("<H", entry, 4)[0]
            is_dir = bool(file_attributes & self._ATTR_DIRECTORY)

            stream = bytes(buf[(i + 1) * 32 : (i + 2) * 32])
            stype = stream[0]
            # Stream Extension: 0xC0 in-use, 0x40 deleted
            if stype not in (self._ENTRY_STREAM, 0x40):
                i += 1
                continue
            flags = stream[1]
            name_length = stream[3]
            first_cluster = struct.unpack_from("<I", stream, 0x14)[0]
            file_size = struct.unpack_from("<Q", stream, 0x18)[0]
            no_fat = bool(flags & self._SF_NO_FAT_CHAIN)

            # Concatenate (secondary_count - 1) File Name entries (0xC1 / 0x41)
            name_chars = bytearray()
            ok = True
            for k in range(secondary_count - 1):
                idx = i + 2 + k
                if idx >= n:
                    ok = False
                    break
                ne = bytes(buf[idx * 32 : (idx + 1) * 32])
                nt = ne[0]
                if nt not in (self._ENTRY_NAME, 0x41):
                    ok = False
                    break
                name_chars.extend(ne[2:32])
            advance = 1 + secondary_count
            if not ok:
                i += advance
                continue

            try:
                decoded = name_chars.decode("utf-16-le", errors="replace")
            except Exception:
                decoded = ""
            if name_length and name_length <= len(decoded):
                decoded = decoded[:name_length]
            name = decoded.rstrip("\x00").strip()

            i += advance

            if not name or name in (".", ".."):
                continue

            if is_dir:
                if first_cluster >= 2 and first_cluster not in visited:
                    child_path = path_prefix.rstrip("/") + "/" + name + "/"
                    subdirs.append((first_cluster, no_fat, file_size, child_path))
                continue

            byte_offset = self._cluster_offset(first_cluster) if first_cluster >= 2 else 0
            dot = name.rfind(".")
            ftype = name[dot + 1 :].upper() if 0 < dot < len(name) - 1 else "UNKNOWN"
            integrity = 60 if is_deleted else 85

            data_runs: list[tuple[int, int]] = []
            if byte_offset > 0 and file_size > 0:
                file_chain = self._collect_chain(first_cluster, no_fat, file_size)
                if file_chain:
                    run_start = self._cluster_offset(file_chain[0])
                    run_len = self._cluster_size
                    from itertools import pairwise

                    for prev, nxt in pairwise(file_chain):
                        if nxt == prev + 1:
                            run_len += self._cluster_size
                        else:
                            data_runs.append((run_start, run_len))
                            run_start = self._cluster_offset(nxt)
                            run_len = self._cluster_size
                    data_runs.append((run_start, run_len))
                    total = sum(length for _, length in data_runs)
                    if total > file_size and data_runs:
                        excess = total - file_size
                        s, length = data_runs[-1]
                        data_runs[-1] = (s, max(0, length - excess))

            file_info: dict = {
                "name": name,
                "type": ftype,
                "offset": byte_offset,
                "size_kb": max(1, -(-file_size // 1024)),
                "size_bytes": file_size,
                "device": self._device,
                "integrity": integrity,
                "mft_path": path_prefix + name,
                "source": "exfat",
                "fs": "exFAT",
                "data_runs": data_runs,
            }
            if is_deleted:
                file_info["deleted"] = True
            file_found_cb(file_info)
            count += 1

        for sub_cluster, sub_no_fat, sub_size, sub_path in subdirs:
            if stop_flag():
                break
            count += self._walk_dir(
                cluster=sub_cluster,
                no_fat_chain=sub_no_fat,
                data_length=sub_size if sub_no_fat else None,
                path_prefix=sub_path,
                stop_flag=stop_flag,
                file_found_cb=file_found_cb,
                visited=visited,
            )
        return count


# ── Ext4Parser ────────────────────────────────────────────────────────────────


class Ext4Parser(BaseFSParser):
    """
    ext4 filesystem parser. Reads superblock, group descriptors, inodes,
    and directory entries to enumerate files on ext2/ext3/ext4 volumes.

    Reference: https://ext4.wiki.kernel.org/index.php/Ext4_Disk_Layout
    Limitations (v1): no journal replay, no inline data, no xattrs,
    no dir_htree beyond single-level, no encrypt/compress.
    """

    name = "ext4"

    # Superblock at byte 1024
    _SB_OFFSET = 1024
    _EXT4_MAGIC = 0xEF53
    _EXT4_EXTENTS_FL = 0x00080000  # inode uses extent tree
    _EXT4_INLINE_DATA_FL = 0x10000000  # inode has inline data (skip)
    _ROOT_INODE = 2

    def __init__(self, raw_device: str, fd: int, base_offset: int = 0) -> None:
        super().__init__(raw_device, fd, base_offset)
        self._block_size: int = 0
        self._inodes_per_group: int = 0
        self._inode_size: int = 0
        self._blocks_per_group: int = 0
        self._first_data_block: int = 0
        self._desc_size: int = 0  # group descriptor size (32 or 64)
        self._ready: bool = False

    # ── BaseFSParser contract ─────────────────────────────────────────────────

    def probe(self) -> bool:
        """Return True iff a valid ext2/3/4 superblock is found at offset 1024."""
        try:
            return self._parse_superblock()
        except Exception as exc:
            _log.debug("[Ext4Parser] probe() raised %s — silent fallback.", exc)
            return False

    def enumerate_files(
        self,
        stop_flag: Callable[[], bool],
        progress_cb: Callable[[int], None],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        if not self._ready and not self.probe():
            return 0
        try:
            count = self._enumerate_from_root(stop_flag, file_found_cb)
        except Exception as exc:
            _log.debug("[Ext4Parser] enumerate_files raised %s.", exc)
            count = 0
        progress_cb(100)
        _log.info("[Ext4Parser] ext4 enumeration complete: %d files found.", count)
        return count

    # ── Superblock parsing ────────────────────────────────────────────────────

    def _parse_superblock(self) -> bool:
        """Read and validate the ext4 superblock at offset 1024."""
        data = self._read_raw(0, self._SB_OFFSET + 256)
        if len(data) < self._SB_OFFSET + 4:
            return False

        sb = data[self._SB_OFFSET :]
        if len(sb) < 0x100:
            return False

        # Magic at superblock[0x38:0x3A]
        magic = struct.unpack_from("<H", sb, 0x38)[0]
        if magic != self._EXT4_MAGIC:
            _log.debug("[Ext4Parser] Bad magic 0x%04X (want 0x%04X).", magic, self._EXT4_MAGIC)
            return False

        # s_log_block_size at 0x18
        s_log_block_size = struct.unpack_from("<I", sb, 0x18)[0]
        block_size = 1024 << s_log_block_size

        if block_size not in (1024, 2048, 4096, 8192):
            _log.debug("[Ext4Parser] Invalid block size %d.", block_size)
            return False

        # s_first_data_block at 0x14
        first_data_block = struct.unpack_from("<I", sb, 0x14)[0]

        # s_blocks_per_group at 0x20
        blocks_per_group = struct.unpack_from("<I", sb, 0x20)[0]

        # s_inodes_per_group at 0x28
        inodes_per_group = struct.unpack_from("<I", sb, 0x28)[0]
        if inodes_per_group == 0:
            _log.debug("[Ext4Parser] inodes_per_group == 0.")
            return False

        # s_inode_size at 0x58 (16-bit field)
        inode_size = struct.unpack_from("<H", sb, 0x58)[0]
        if inode_size not in (128, 256, 512):
            _log.debug("[Ext4Parser] Invalid inode size %d.", inode_size)
            return False

        # s_desc_size at 0xFE (LE u16) — 0 means 32
        desc_size = struct.unpack_from("<H", sb, 0xFE)[0] if len(sb) >= 0x100 else 0
        if desc_size == 0:
            desc_size = 32

        self._block_size = block_size
        self._blocks_per_group = blocks_per_group
        self._inodes_per_group = inodes_per_group
        self._inode_size = inode_size
        self._first_data_block = first_data_block
        self._desc_size = desc_size
        self._ready = True

        _log.info(
            "[Ext4Parser] ext4 superblock OK — block_size=%d, inode_size=%d, "
            "inodes_per_group=%d, first_data_block=%d.",
            block_size,
            inode_size,
            inodes_per_group,
            first_data_block,
        )
        return True

    # ── Group descriptor helpers ───────────────────────────────────────────────

    def _get_inode_table_block(self, group: int) -> int:
        """Return the block number of the inode table for *group*."""
        gdt_start_block = self._first_data_block + 1
        gdt_offset = gdt_start_block * self._block_size + group * self._desc_size
        try:
            raw = self._read_raw(gdt_offset, max(32, self._desc_size))
        except OSError:
            return 0
        if len(raw) < 12:
            return 0
        # bg_inode_table_lo at offset 8 in the group descriptor
        return struct.unpack_from("<I", raw, 8)[0]

    # ── Inode helpers ──────────────────────────────────────────────────────────

    def _read_inode(self, inode_num: int) -> bytes | None:
        """Read the raw inode bytes for *inode_num* (1-based)."""
        group = (inode_num - 1) // self._inodes_per_group
        index = (inode_num - 1) % self._inodes_per_group
        inode_table_block = self._get_inode_table_block(group)
        if inode_table_block == 0:
            return None
        inode_offset = inode_table_block * self._block_size + index * self._inode_size
        try:
            raw = self._read_raw(inode_offset, self._inode_size)
        except OSError:
            return None
        if len(raw) < 128:
            return None
        return raw

    # ── Extent tree ───────────────────────────────────────────────────────────

    def _parse_extents(self, inode_data: bytes) -> list[tuple[int, int]]:
        """
        Parse the ext4 extent tree from inode_data[40:100].
        Returns list of (byte_offset, byte_length) tuples.
        """
        ext_header = inode_data[40:52]
        if len(ext_header) < 12:
            return []
        magic = struct.unpack_from("<H", ext_header, 0)[0]
        if magic != 0xF30A:
            return []
        num_entries = struct.unpack_from("<H", ext_header, 2)[0]
        depth = struct.unpack_from("<H", ext_header, 6)[0]

        runs: list[tuple[int, int]] = []
        if depth == 0:
            # Leaf node — entries are ext4_extent structs (12 bytes each)
            for i in range(min(num_entries, 4)):  # max 4 extents in inode
                offset = 40 + 12 + i * 12
                if offset + 12 > len(inode_data):
                    break
                ee_len = struct.unpack_from("<H", inode_data, offset + 4)[0]
                ee_start_hi = struct.unpack_from("<H", inode_data, offset + 6)[0]
                ee_start_lo = struct.unpack_from("<I", inode_data, offset + 8)[0]
                start_block = (ee_start_hi << 32) | ee_start_lo
                byte_offset = start_block * self._block_size
                byte_length = ee_len * self._block_size
                if byte_offset > 0 and byte_length > 0:
                    runs.append((byte_offset, byte_length))
        return runs

    # ── Block pointer helpers (non-extent inodes) ─────────────────────────────

    def _block_pointers(self, inode_data: bytes) -> list[tuple[int, int]]:
        """
        Read direct block pointers (legacy non-extent inodes).
        Returns list of (byte_offset, byte_length) for non-zero pointers.
        """
        runs: list[tuple[int, int]] = []
        for i in range(12):  # direct block pointers only
            bp_offset = 40 + i * 4
            if bp_offset + 4 > len(inode_data):
                break
            blk = struct.unpack_from("<I", inode_data, bp_offset)[0]
            if blk != 0:
                runs.append((blk * self._block_size, self._block_size))
        return runs

    # ── Directory reader ───────────────────────────────────────────────────────

    def _read_dir_block(self, block_num: int) -> list[tuple[int, int, str]]:
        """
        Read one directory block and return list of (inode, file_type, name) tuples.
        Skips entries with inode == 0.
        """
        entries: list[tuple[int, int, str]] = []
        try:
            raw = self._read_raw(block_num * self._block_size, self._block_size)
        except OSError:
            return entries

        pos = 0
        while pos + 8 <= len(raw):
            inode = struct.unpack_from("<I", raw, pos)[0]
            rec_len = struct.unpack_from("<H", raw, pos + 4)[0]
            if rec_len < 8:
                break
            name_len = raw[pos + 6]
            file_type = raw[pos + 7]
            if inode != 0 and name_len > 0 and pos + 8 + name_len <= len(raw):
                try:
                    name = raw[pos + 8 : pos + 8 + name_len].decode("utf-8", errors="replace")
                except Exception:
                    name = f"_file_{inode}"
                entries.append((inode, file_type, name))
            pos += rec_len
        return entries

    # ── Main enumeration ───────────────────────────────────────────────────────

    def _enumerate_from_root(
        self,
        stop_flag: Callable[[], bool],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        """Walk the directory tree starting from root inode 2."""
        count = 0
        visited_dirs: set[int] = set()
        queue: list[tuple[int, str]] = [(self._ROOT_INODE, "/")]

        while queue and not stop_flag():
            dir_inode, path_prefix = queue.pop(0)
            if dir_inode in visited_dirs:
                continue
            visited_dirs.add(dir_inode)

            inode_data = self._read_inode(dir_inode)
            if inode_data is None:
                continue

            # Get directory block list
            i_flags = struct.unpack_from("<I", inode_data, 32)[0]
            use_extents = bool(i_flags & self._EXT4_EXTENTS_FL)

            if use_extents:
                block_runs = self._parse_extents(inode_data)
            else:
                block_runs = self._block_pointers(inode_data)

            for byte_off, _byte_len in block_runs:
                if stop_flag():
                    return count
                block_num = byte_off // self._block_size
                entries = self._read_dir_block(block_num)
                for entry_inode, file_type, name in entries:
                    if stop_flag():
                        return count
                    if name in (".", "..") or entry_inode < 11:
                        continue  # skip system inodes and dots
                    child_path = path_prefix.rstrip("/") + "/" + name

                    if file_type == 2:  # directory
                        if entry_inode not in visited_dirs:
                            queue.append((entry_inode, child_path + "/"))
                    elif file_type == 1:  # regular file
                        info = self._make_file_info(entry_inode, name, child_path)
                        if info is not None:
                            file_found_cb(info)
                            count += 1

        return count

    def _make_file_info(self, inode_num: int, name: str, path: str) -> dict | None:
        """Build a file_info dict for a regular file inode."""
        try:
            inode_data = self._read_inode(inode_num)
            if inode_data is None:
                return None

            i_size_lo = struct.unpack_from("<I", inode_data, 4)[0]
            i_size_hi = (
                struct.unpack_from("<I", inode_data, 108)[0] if len(inode_data) >= 112 else 0
            )
            file_size = (i_size_hi << 32) | i_size_lo

            i_dtime = struct.unpack_from("<I", inode_data, 20)[0]
            i_links_count = struct.unpack_from("<H", inode_data, 26)[0]
            i_flags = struct.unpack_from("<I", inode_data, 32)[0]

            is_deleted = i_dtime != 0 or i_links_count == 0
            integrity = 60 if is_deleted else 85

            use_extents = bool(i_flags & self._EXT4_EXTENTS_FL)
            if use_extents:
                data_runs = self._parse_extents(inode_data)
            else:
                data_runs = self._block_pointers(inode_data)

            byte_offset = data_runs[0][0] if data_runs else 0

            dot = name.rfind(".")
            ftype = name[dot + 1 :].upper() if 0 < dot < len(name) - 1 else "UNKNOWN"

            return {
                "name": name,
                "type": ftype,
                "offset": byte_offset,
                "size_kb": max(1, -(-file_size // 1024)),
                "size_bytes": file_size,
                "device": self._device,
                "integrity": integrity,
                "mft_path": path,
                "source": "ext4",
                "fs": "ext4",
                "data_runs": data_runs,
            }
        except Exception as exc:
            _log.debug("[Ext4Parser] _make_file_info(%d) raised %s.", inode_num, exc)
            return None


# ── HFSPlusParser ─────────────────────────────────────────────────────────────


class HFSPlusParser(BaseFSParser):
    """
    HFS+ (Mac OS Extended) filesystem parser.
    Reads the Volume Header and Catalog B-Tree to enumerate files.

    Reference: Apple Technical Note TN1150 "HFS Plus Volume Format"
    Note: HFS+ uses Big-Endian byte order throughout.
    Limitations (v1): no HFS+ journal replay, no resource forks,
    no compression (HFS+ transparent compression), no Unicode normalization.
    """

    name = "HFS+"

    _VH_OFFSET = 1024  # Volume Header at byte 1024
    _HFSPLUS_SIG = 0x482B  # "H+"
    _HFSX_SIG = 0x4858  # "HX"
    _BTREE_NODE_SIZE = 512  # default; read from B-tree header

    def __init__(self, raw_device: str, fd: int, base_offset: int = 0) -> None:
        super().__init__(raw_device, fd, base_offset)
        self._block_size: int = 0
        self._total_blocks: int = 0
        self._ready: bool = False

    # ── BaseFSParser contract ─────────────────────────────────────────────────

    def probe(self) -> bool:
        """Return True iff the volume has an HFS+ or HFSX signature."""
        try:
            return self._parse_volume_header()
        except Exception as exc:
            _log.debug("[HFSPlusParser] probe() raised %s — silent fallback.", exc)
            return False

    def enumerate_files(
        self,
        stop_flag: Callable[[], bool],
        progress_cb: Callable[[int], None],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        if not self._ready and not self.probe():
            return 0
        count = 0
        try:
            count = self._walk_catalog(stop_flag, file_found_cb)
        except Exception as exc:
            _log.debug("[HFSPlusParser] enumerate_files raised %s.", exc)
        progress_cb(100)
        _log.info("[HFSPlusParser] HFS+ enumeration complete: %d files found.", count)
        return count

    # ── Volume Header parsing ──────────────────────────────────────────────────

    def _parse_volume_header(self) -> bool:
        """Read and validate the HFS+ Volume Header at byte 1024."""
        data = self._read_raw(self._VH_OFFSET, 162)
        if len(data) < 162:
            return False

        # Signature at offset 0 (BE u16)
        sig = struct.unpack_from(">H", data, 0)[0]
        if sig not in (self._HFSPLUS_SIG, self._HFSX_SIG):
            _log.debug("[HFSPlusParser] Bad signature 0x%04X.", sig)
            return False

        # blockSize at offset 40 (BE u32)
        block_size = struct.unpack_from(">I", data, 40)[0]
        if block_size < 512:
            _log.debug("[HFSPlusParser] Invalid block size %d.", block_size)
            return False
        # Must be a power of 2
        if block_size & (block_size - 1) != 0:
            _log.debug("[HFSPlusParser] Block size %d not a power of 2.", block_size)
            return False

        # totalBlocks at offset 44 (BE u32)
        total_blocks = struct.unpack_from(">I", data, 44)[0]
        if total_blocks == 0:
            _log.debug("[HFSPlusParser] totalBlocks == 0.")
            return False

        self._block_size = block_size
        self._total_blocks = total_blocks
        self._ready = True
        self._vh_data = data  # cache for enumerate_files

        _log.info(
            "[HFSPlusParser] HFS+/HFSX volume detected (sig=0x%04X, blockSize=%d, totalBlocks=%d).",
            sig,
            block_size,
            total_blocks,
        )
        return True

    # ── Catalog B-Tree walker ──────────────────────────────────────────────────

    def _walk_catalog(
        self,
        stop_flag: Callable[[], bool],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        """Walk the Catalog B-Tree leaf nodes and emit file records."""
        count = 0
        try:
            # Volume Header cached from probe
            vh = self._vh_data

            # catalogFile fork info starts at offset 96 in Volume Header
            # extents start at offset 96 + 32 = 128
            catalog_ext_offset = 128
            if len(vh) < catalog_ext_offset + 8:
                return 0

            # First extent: startBlock (BE u32) + blockCount (BE u32)
            start_block = struct.unpack_from(">I", vh, catalog_ext_offset)[0]
            if start_block == 0:
                return 0

            # Read the B-Tree header node (node 0) at start_block * blockSize
            node0_offset = start_block * self._block_size
            node0 = self._read_raw(node0_offset, 512)
            if len(node0) < 256:
                return 0

            # Node descriptor: 14 bytes
            # BTHeaderRec follows at offset 14
            # firstLeafNode at offset 14 + 8 = 22 (BE u32)
            if len(node0) < 26:
                return 0
            first_leaf = struct.unpack_from(">I", node0, 22)[0]
            node_size = struct.unpack_from(">H", node0, 30)[0]
            if node_size < 512:
                node_size = 512

            if first_leaf == 0:
                return 0

            # Traverse leaf nodes
            current_node = first_leaf
            visited_nodes: set[int] = set()

            while current_node != 0 and not stop_flag():
                if current_node in visited_nodes:
                    break
                visited_nodes.add(current_node)

                node_offset = start_block * self._block_size + current_node * node_size
                try:
                    node_data = self._read_raw(node_offset, node_size)
                except OSError:
                    break

                if len(node_data) < 14:
                    break

                # Node descriptor
                flink = struct.unpack_from(">I", node_data, 0)[0]
                kind = struct.unpack_from(">b", node_data, 8)[0]  # signed byte
                num_records = struct.unpack_from(">H", node_data, 10)[0]

                if kind != -1:  # not a leaf node
                    current_node = flink
                    continue

                # Parse records using the offset table at the end of the node
                for rec_idx in range(num_records):
                    if stop_flag():
                        return count
                    try:
                        # Offset table entries are BE u16 at end of node, in reverse
                        table_entry_offset = node_size - (rec_idx + 1) * 2
                        if table_entry_offset < 14:
                            break
                        rec_offset = struct.unpack_from(">H", node_data, table_entry_offset)[0]

                        if rec_offset + 8 > len(node_data):
                            continue

                        # Skip key: first 2 bytes = key length (BE u16)
                        key_len = struct.unpack_from(">H", node_data, rec_offset)[0]
                        data_offset = rec_offset + 2 + key_len
                        # Align to 2 bytes
                        if data_offset % 2 != 0:
                            data_offset += 1

                        if data_offset + 2 > len(node_data):
                            continue

                        rec_type = struct.unpack_from(">H", node_data, data_offset)[0]
                        if rec_type != 0x0002:  # kHFSPlusFileRecord
                            continue

                        # File record: CNID at data_offset + 8 (BE u32)
                        if data_offset + 90 > len(node_data):
                            continue

                        # dataFork at data_offset + 88: logicalSize (BE u64)
                        logical_size = struct.unpack_from(">Q", node_data, data_offset + 88)[0]
                        # First extent of dataFork: startBlock at data_offset + 96
                        if data_offset + 104 > len(node_data):
                            continue
                        first_extent_start = struct.unpack_from(">I", node_data, data_offset + 96)[
                            0
                        ]
                        first_extent_count = struct.unpack_from(">I", node_data, data_offset + 100)[
                            0
                        ]

                        byte_offset = first_extent_start * self._block_size
                        byte_length = first_extent_count * self._block_size

                        # Extract name from key (parent ID = 4 bytes, then Pascal string)
                        if rec_offset + 6 + 2 > len(node_data):
                            name = "_hfsplus_file"
                        else:
                            name_len_chars = struct.unpack_from(">H", node_data, rec_offset + 6)[0]
                            name_bytes_len = name_len_chars * 2
                            name_start = rec_offset + 8
                            if name_start + name_bytes_len <= len(node_data):
                                try:
                                    name = node_data[
                                        name_start : name_start + name_bytes_len
                                    ].decode("utf-16-be", errors="replace")
                                except Exception:
                                    name = "_hfsplus_file"
                            else:
                                name = "_hfsplus_file"

                        dot = name.rfind(".")
                        ftype = name[dot + 1 :].upper() if 0 < dot < len(name) - 1 else "UNKNOWN"

                        file_info: dict = {
                            "name": name,
                            "type": ftype,
                            "offset": byte_offset,
                            "size_kb": max(1, -(-logical_size // 1024)),
                            "size_bytes": logical_size,
                            "device": self._device,
                            "integrity": 85,
                            "mft_path": "/" + name,
                            "source": "hfs+",
                            "fs": "HFS+",
                            "data_runs": [(byte_offset, byte_length)] if byte_length > 0 else [],
                        }
                        file_found_cb(file_info)
                        count += 1

                    except Exception as exc:
                        _log.debug("[HFSPlusParser] Record parse error: %s", exc)
                        continue

                current_node = flink

        except Exception as exc:
            _log.debug("[HFSPlusParser] _walk_catalog raised %s.", exc)

        return count


# ── APFSParser ────────────────────────────────────────────────────────────────


class APFSParser(BaseFSParser):
    """
    APFS (Apple File System) parser — v1 partial.

    APFS is intentionally complex: variable-size B-Tree keys, copy-on-write
    snapshots, transaction-id resolution via Object Maps, optional FileVault
    encryption. A complete file walker is several thousand lines. v1 ships
    a useful subset:

      * Full NX Superblock (NXSB) parsing — validates magic, block size,
        block count, container UUID, max-filesystems count, FS-OID array.
      * Volume Superblock (APSB) discovery — locates each volume's APSB by
        scanning the early checkpoint region (deterministic in clean images,
        best-effort on damaged ones).
      * Encryption detection — inspects ``apfs_fs_flags`` bit 0
        (APFS_FS_UNENCRYPTED) on each volume found.
      * Multi-volume awareness — every located volume is logged with name
        and encryption state so the user knows what's on the container.

    Walking the Filesystem B-Tree (inode/extent/dir-rec records) is still
    deferred to a future revision; ``enumerate_files`` returns 0 and the
    FileCarver handles actual recovery. The point of v1 is to give an
    honest, informative diagnosis rather than silently delegate.

    Reference: Apple File System Reference, June 2020.
    """

    name = "APFS"

    _NXSB_MAGIC = b"NXSB"
    _APSB_MAGIC = b"APSB"

    # apfs_fs_flags bits (apfs_volume_superblock)
    _APFS_FS_UNENCRYPTED = 0x00000001

    # Object header type field (lower 16 bits)
    _OBJECT_TYPE_MASK = 0x0000FFFF
    _OBJECT_TYPE_FS = 0x0000000D  # APFS_OBJECT_TYPE_FS (volume superblock)

    # Brute-force search window for APSB blocks. Real containers place them
    # within the first checkpoint area; 4096 blocks ~= 16 MiB at 4 KiB.
    _APSB_SCAN_BLOCKS = 4096

    def __init__(self, raw_device: str, fd: int, base_offset: int = 0) -> None:
        super().__init__(raw_device, fd, base_offset)
        self._nx_ready: bool = False
        self._nx_block_size: int = 0
        self._nx_block_count: int = 0
        self._nx_omap_oid: int = 0
        self._nx_max_file_systems: int = 0
        self._nx_fs_oids: list[int] = []

    # ── BaseFSParser contract ─────────────────────────────────────────────────

    def probe(self) -> bool:
        """Return True iff an APFS NX Superblock is found at offset 0."""
        try:
            data = self._read_raw(0, 40)
            if len(data) < 40:
                return False
            if data[32:36] != self._NXSB_MAGIC:
                _log.debug("[APFSParser] Bad NXSB magic.")
                return False
            nx_block_size = struct.unpack_from("<I", data, 36)[0]
            if nx_block_size < 4096:
                _log.debug("[APFSParser] nx_block_size=%d < 4096.", nx_block_size)
                return False
            _log.info(
                "[APFSParser] APFS container detected on %s (block_size=%d).",
                self._device,
                nx_block_size,
            )
            return True
        except Exception as exc:
            _log.debug("[APFSParser] probe() raised %s — silent fallback.", exc)
            return False

    def enumerate_files(
        self,
        stop_flag: Callable[[], bool],
        progress_cb: Callable[[int], None],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        try:
            if not self._parse_nx_superblock():
                _log.info(
                    "[APFSParser] NX Superblock not parsable — APFS enumeration "
                    "skipped, carver will run."
                )
                progress_cb(100)
                return 0
            if stop_flag():
                progress_cb(100)
                return 0

            volumes = self._discover_volumes()
            if not volumes:
                _log.info(
                    "[APFSParser] APFS container detected (block_size=%d, "
                    "max_fs=%d) but no APSB blocks found — falling back to "
                    "Deep Scan carving.",
                    self._nx_block_size,
                    self._nx_max_file_systems,
                )
                progress_cb(100)
                return 0

            encrypted = sum(1 for v in volumes if v["encrypted"])
            unencrypted = len(volumes) - encrypted
            _log.info(
                "[APFSParser] APFS container has %d volume(s): %d unencrypted, "
                "%d encrypted. Structural enumeration not implemented in v1; "
                "falling back to Deep Scan carving.",
                len(volumes),
                unencrypted,
                encrypted,
            )
            for v in volumes:
                state = "encrypted" if v["encrypted"] else "unencrypted"
                name = v.get("volume_name") or "(unnamed)"
                _log.info(
                    "[APFSParser]   volume[%d] %s — %s @ block %d",
                    v["index"],
                    name,
                    state,
                    v["block"],
                )

            progress_cb(100)
            return 0
        except Exception as exc:
            _log.debug("[APFSParser] enumerate_files raised %s — fallback.", exc)
            progress_cb(100)
            return 0

    # ── NX Superblock ────────────────────────────────────────────────────────

    def _parse_nx_superblock(self) -> bool:
        """Read full NXSB header and cache OID array for volume discovery."""
        if self._nx_ready:
            return True
        try:
            head = self._read_raw(0, 4096)
        except OSError:
            return False
        if len(head) < 0xB8 + 8:
            return False
        if head[32:36] != self._NXSB_MAGIC:
            return False

        nx_block_size = struct.unpack_from("<I", head, 0x24)[0]
        nx_block_count = struct.unpack_from("<Q", head, 0x28)[0]
        nx_omap_oid = struct.unpack_from("<Q", head, 0xA0)[0]
        nx_max_fs = struct.unpack_from("<I", head, 0xB4)[0]

        if nx_block_size < 4096 or nx_block_size > 65_536:
            return False
        if nx_block_count == 0:
            return False
        # max_file_systems is bounded by the spec to 100 (NX_MAX_FILE_SYSTEMS).
        if nx_max_fs == 0 or nx_max_fs > 100:
            return False

        # Read the FS OID array if the block is large enough.
        fs_oids: list[int] = []
        if len(head) >= 0xB8 + nx_max_fs * 8:
            for i in range(nx_max_fs):
                oid = struct.unpack_from("<Q", head, 0xB8 + i * 8)[0]
                if oid != 0:
                    fs_oids.append(oid)

        self._nx_block_size = nx_block_size
        self._nx_block_count = nx_block_count
        self._nx_omap_oid = nx_omap_oid
        self._nx_max_file_systems = nx_max_fs
        self._nx_fs_oids = fs_oids
        self._nx_ready = True
        _log.info(
            "[APFSParser] NX Superblock OK — block_size=%d, block_count=%d, "
            "max_fs=%d, populated_fs=%d.",
            nx_block_size,
            nx_block_count,
            nx_max_fs,
            len(fs_oids),
        )
        return True

    # ── Volume superblock discovery ──────────────────────────────────────────

    def _discover_volumes(self) -> list[dict]:
        """
        Locate Volume Superblocks (APSB).

        We avoid implementing the Object Map B-Tree (the proper way to resolve
        a volume OID to its physical block). Instead we scan the first
        ``_APSB_SCAN_BLOCKS`` blocks for the APSB magic — sufficient for clean
        containers and informative on damaged ones. The block size is taken
        from the NX Superblock.
        """
        if not self._nx_ready:
            return []
        result: list[dict] = []
        bs = self._nx_block_size
        seen_blocks: set[int] = set()
        try:
            for blk in range(self._APSB_SCAN_BLOCKS):
                if len(result) >= self._nx_max_file_systems:
                    break
                offset = blk * bs
                try:
                    raw = self._read_raw(offset, bs)
                except OSError:
                    continue
                if len(raw) < 0x90:
                    break
                if raw[32:36] != self._APSB_MAGIC:
                    continue
                if blk in seen_blocks:
                    continue
                seen_blocks.add(blk)
                volume_info = self._parse_apsb(raw, block=blk)
                if volume_info is not None:
                    volume_info["index"] = len(result)
                    result.append(volume_info)
        except Exception as exc:
            _log.debug("[APFSParser] APSB scan raised %s — partial result.", exc)
        return result

    def _parse_apsb(self, raw: bytes, *, block: int) -> dict | None:
        """Extract encryption flag + name from an APSB block."""
        if len(raw) < 0x100:
            return None
        if raw[32:36] != self._APSB_MAGIC:
            return None
        try:
            apfs_fs_flags = struct.unpack_from("<Q", raw, 0x88)[0]
        except struct.error:
            return None
        encrypted = (apfs_fs_flags & self._APFS_FS_UNENCRYPTED) == 0

        # apfs_volname is a 256-byte UTF-8 C-string that lives at offset
        # 0x2D0 in the volume superblock per the APFS reference.
        volume_name: str | None = None
        if len(raw) >= 0x2D0 + 256:
            name_blob = bytes(raw[0x2D0 : 0x2D0 + 256])
            nul = name_blob.find(b"\x00")
            if nul > 0:
                try:
                    volume_name = name_blob[:nul].decode("utf-8")
                except UnicodeDecodeError:
                    volume_name = None
        return {
            "block": block,
            "encrypted": encrypted,
            "volume_name": volume_name,
            "fs_flags": apfs_fs_flags,
        }


# ── Partition tables ──────────────────────────────────────────────────────────


@dataclass
class Partition:
    """One entry of a partition table, in bytes from the start of the device."""

    index: int  # 1-based, in table order (logical MBR partitions follow primaries)
    start: int
    size: int  # 0 when unknown
    scheme: str  # "MBR", "GPT" or "guess"
    type_code: str  # "0x0C" for MBR, the type GUID for GPT


_MBR_EXTENDED = frozenset({0x05, 0x0F, 0x85})
_MBR_PROTECTIVE_GPT = 0xEE
_MBR_MAX_LOGICAL = 128
_GPT_MAX_ENTRIES = 256
# Where the first partition of a disk usually starts (sectors): DOS/XP-era
# disks used 63, Vista and later 2048. Tried when the partition table is gone.
_GUESSED_STARTS = (63, 2048, 128, 32)


def _mbr_entries(sector: bytes) -> list[tuple[int, int, int, int]]:
    """(status, type, first_lba, sector_count) of the 4 slots of an MBR/EBR."""
    out = []
    for i in range(4):
        base = 0x1BE + i * 16
        status = sector[base]
        ptype = sector[base + 4]
        lba, count = struct.unpack_from("<II", sector, base + 8)
        out.append((status, ptype, lba, count))
    return out


def _read_gpt(fd: int) -> list[Partition]:
    for sector_size in (512, 4096):
        try:
            hdr = _pread(fd, sector_size, 92)
        except OSError:
            continue
        if len(hdr) < 92 or hdr[:8] != b"EFI PART":
            continue
        entry_lba = struct.unpack_from("<Q", hdr, 72)[0]
        count = min(struct.unpack_from("<I", hdr, 80)[0], _GPT_MAX_ENTRIES)
        esize = struct.unpack_from("<I", hdr, 84)[0]
        if esize < 128 or esize > 4096 or entry_lba == 0:
            continue
        try:
            table = _pread(fd, entry_lba * sector_size, count * esize)
        except OSError:
            continue
        parts: list[Partition] = []
        for i in range(len(table) // esize):
            entry = table[i * esize : (i + 1) * esize]
            if entry[:16] == bytes(16):
                continue
            first, last = struct.unpack_from("<QQ", entry, 32)
            if first == 0 or last < first:
                continue
            guid = entry[:16]
            type_code = (
                f"{struct.unpack_from('<I', guid, 0)[0]:08X}-"
                f"{struct.unpack_from('<H', guid, 4)[0]:04X}-"
                f"{struct.unpack_from('<H', guid, 6)[0]:04X}-"
                f"{guid[8:10].hex().upper()}-{guid[10:16].hex().upper()}"
            )
            parts.append(
                Partition(
                    index=len(parts) + 1,
                    start=first * sector_size,
                    size=(last - first + 1) * sector_size,
                    scheme="GPT",
                    type_code=type_code,
                )
            )
        return parts
    return []


def _read_ebr_chain(fd: int, ext_lba: int, parts: list[Partition]) -> None:
    """Append the logical partitions of an extended partition (linked EBRs)."""
    cur = ext_lba
    seen: set[int] = set()
    while cur not in seen and len(seen) < _MBR_MAX_LOGICAL:
        seen.add(cur)
        try:
            ebr = _pread(fd, cur * 512, 512)
        except OSError:
            return
        if len(ebr) < 512 or ebr[510:512] != b"\x55\xaa":
            return
        (_, ptype, rel, count), (_, next_type, next_rel, _), *_ = _mbr_entries(ebr)
        if ptype and rel and count and ptype not in _MBR_EXTENDED:
            parts.append(
                Partition(
                    index=len(parts) + 1,
                    start=(cur + rel) * 512,
                    size=count * 512,
                    scheme="MBR",
                    type_code=f"0x{ptype:02X}",
                )
            )
        if next_type not in _MBR_EXTENDED or next_rel == 0:
            return
        cur = ext_lba + next_rel


def read_partition_table(fd: int) -> list[Partition]:
    """
    Partitions of a whole-disk source (physical drive or disk image): MBR
    primaries, MBR logical partitions inside extended ones, or GPT. Returns
    [] when sector 0 holds no plausible partition table.
    """
    try:
        sector0 = _pread(fd, 0, 512)
    except OSError:
        return []
    if len(sector0) < 512 or sector0[510:512] != b"\x55\xaa":
        return []
    entries = _mbr_entries(sector0)
    if any(ptype == _MBR_PROTECTIVE_GPT for _, ptype, _, _ in entries):
        gpt = _read_gpt(fd)
        if gpt:
            return gpt
    # A volume boot sector also ends in 55 AA: only accept slots that look
    # like a partition table (status 00/80, non-empty entries).
    if any(status not in (0x00, 0x80) for status, _, _, _ in entries):
        return []
    parts: list[Partition] = []
    for _, ptype, lba, count in entries:
        if ptype == 0 or lba == 0 or count == 0 or ptype == _MBR_PROTECTIVE_GPT:
            continue
        if ptype in _MBR_EXTENDED:
            _read_ebr_chain(fd, lba, parts)
            continue
        parts.append(
            Partition(
                index=len(parts) + 1,
                start=lba * 512,
                size=count * 512,
                scheme="MBR",
                type_code=f"0x{ptype:02X}",
            )
        )
    return parts


# ── Volume sets (whole disks) ─────────────────────────────────────────────────


class VolumeSet(BaseFSParser):
    """
    The filesystems found on the partitions of a whole disk, enumerated one
    after the other. Each parser reads its volume as if it started at 0; the
    offsets and data runs it emits are shifted here to device offsets, so
    extraction and carving dedup work on the raw disk or its image.
    """

    def __init__(
        self,
        raw_device: str,
        fd: int,
        volumes: list[tuple[BaseFSParser, Partition]],
    ) -> None:
        super().__init__(raw_device, fd)
        self.volumes = volumes
        names: list[str] = []
        for parser, _ in volumes:
            if parser.name not in names:
                names.append(parser.name)
        self.name = "+".join(names) or "UNKNOWN"

    def probe(self) -> bool:
        return bool(self.volumes)

    def enumerate_files(
        self,
        stop_flag: Callable[[], bool],
        progress_cb: Callable[[int], None],
        file_found_cb: Callable[[dict], None],
    ) -> int:
        total = len(self.volumes)
        several = total > 1
        count = 0
        for k, (parser, part) in enumerate(self.volumes):
            if stop_flag():
                break
            shift = part.start
            label = f"/Partition {part.index} ({parser.name})"

            def _emit(
                info: dict, shift: int = shift, label: str = label, idx: int = part.index
            ) -> None:
                if info.get("offset"):
                    info["offset"] = int(info["offset"]) + shift
                runs = info.get("data_runs")
                if runs:
                    info["data_runs"] = [(int(s) + shift, int(n)) for s, n in runs]
                info["partition"] = idx
                if several and info.get("mft_path"):
                    info["mft_path"] = label + str(info["mft_path"])
                file_found_cb(info)

            def _progress(pct: int, k: int = k) -> None:
                progress_cb(min(100, (k * 100 + max(0, min(100, pct))) // total))

            try:
                count += parser.enumerate_files(stop_flag, _progress, _emit)
            except Exception as exc:
                _log.warning(
                    "[VolumeSet] %s on partition %d failed: %s", parser.name, part.index, exc
                )
        progress_cb(100)
        return count


# ── FS registry ───────────────────────────────────────────────────────────────

# Append new BaseFSParser subclasses (Ext4Parser, ApfsParser, …) here. Order
# matters only if two parsers could probe() True on the same volume — put the
# most specific first.
FS_PARSERS: list[type[BaseFSParser]] = [
    NTFSParser,
    FAT32Parser,
    FAT16Parser,
    ExFATParser,
    Ext4Parser,
    HFSPlusParser,
    APFSParser,
]


def _probe_at(raw_device: str, fd: int, base_offset: int) -> BaseFSParser | None:
    """First registered parser that recognises a volume at *base_offset*."""
    for cls in FS_PARSERS:
        try:
            parser = cls(raw_device, fd, base_offset)
            if isinstance(parser, NTFSParser):
                parser._is_physical = False  # partitions are handled by detect_fs()
            if parser.probe():
                return parser
        except Exception as exc:
            _log.debug(
                "[detect_fs] %s raised on %s @%d: %s", cls.__name__, raw_device, base_offset, exc
            )
    return None


def detect_fs(raw_device: str, fd: int) -> BaseFSParser | None:
    """
    Find the filesystem(s) of a source. Returns None when none is recognised;
    the caller then falls through to signature carving.

    1. A volume starting at offset 0: drive letter, partition image, camera
       card formatted without a partition table.
    2. A whole disk (physical drive or disk image): every partition of its
       MBR/GPT is probed, and the matches are returned as one VolumeSet.
    3. A whole disk whose partition table is unreadable: volumes are looked
       for where partitions usually start (sector 63, 2048, ...).

    Silent: any exception from a probe is logged at DEBUG level.
    """
    parser = _probe_at(raw_device, fd, 0)
    if parser is not None:
        _log.info("[detect_fs] %s matched on %s.", parser.name, raw_device)
        return parser

    parts = read_partition_table(fd)
    if not parts:
        parts = [
            Partition(index=1, start=lba * 512, size=0, scheme="guess", type_code="")
            for lba in _GUESSED_STARTS
        ]
    volumes: list[tuple[BaseFSParser, Partition]] = []
    for part in parts:
        found = _probe_at(raw_device, fd, part.start)
        if found is None:
            continue
        volumes.append((found, part))
        _log.info(
            "[detect_fs] %s partition %d (%s %s) at %d: %s.",
            raw_device,
            part.index,
            part.scheme,
            part.type_code,
            part.start,
            found.name,
        )
        if part.scheme == "guess":
            break  # one volume is all a guess can give
    if volumes:
        return VolumeSet(raw_device, fd, volumes)
    _log.info("[detect_fs] No FS parser matched %s — carving only.", raw_device)
    return None
