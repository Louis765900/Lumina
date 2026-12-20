"""
Whole-disk images: partition tables (MBR, extended, GPT), FAT12/16/32 volumes
found inside them, and files read back through their data runs.

Every image is built in Python (no mtools / mkfs needed), so the tests run the
same on Windows and Linux.
"""

from __future__ import annotations

import itertools
import os
import struct
import tempfile

import pytest

from app.core.dedup import claimed_runs
from app.core.extraction import iter_file_bytes, plan_reads, recovery_relpath, unique_path
from app.core.fs_parser import (
    FAT16Parser,
    FAT32Parser,
    VolumeSet,
    _lfn_checksum,
    detect_fs,
    read_aligned,
    read_partition_table,
)

SECTOR = 512


# ── FAT volume builder ────────────────────────────────────────────────────────


def _jpeg(size: int, seed: int) -> bytes:
    body = bytes((seed * 31 + i * 7) & 0xFF for i in range(size - 6))
    return b"\xff\xd8\xff\xe0" + body + b"\xff\xd9"


def _short_name(name: str, tail: int) -> tuple[bytes, bool]:
    """(11-byte 8.3 name, needs_lfn)."""
    stem, _, ext = name.rpartition(".") if "." in name else (name, "", "")
    fits = (
        name == name.upper()
        and 0 < len(stem) <= 8
        and len(ext) <= 3
        and all(c.isascii() and (c.isalnum() or c in "_-") for c in stem + ext)
    )
    if fits:
        return (stem.ljust(8) + ext.ljust(3)).encode("ascii"), False
    clean = "".join(c for c in stem.upper() if c.isascii() and c.isalnum())[:6] or "FILE"
    ext3 = "".join(c for c in ext.upper() if c.isascii() and c.isalnum())[:3]
    tag = f"~{tail}"
    return ((clean[: 8 - len(tag)] + tag).ljust(8) + ext3.ljust(3)).encode("ascii"), True


def _lfn_entries(name: str, checksum: int) -> list[bytes]:
    units = name.encode("utf-16-le")
    chars = [units[i : i + 2] for i in range(0, len(units), 2)]
    pieces = [chars[i : i + 13] for i in range(0, len(chars), 13)]
    out = []
    for seq, piece in enumerate(pieces, start=1):
        raw = b"".join(piece)
        if len(piece) < 13:
            raw += b"\x00\x00"
        raw = raw.ljust(26, b"\xff")
        entry = bytearray(32)
        entry[0] = seq | (0x40 if seq == len(pieces) else 0)
        entry[0x01:0x0B] = raw[0:10]
        entry[0x0B] = 0x0F
        entry[0x0D] = checksum
        entry[0x0E:0x1A] = raw[10:22]
        entry[0x1C:0x20] = raw[22:26]
        out.append(bytes(entry))
    return list(reversed(out))  # stored last piece first


class FatVolume:
    """Minimal FAT12/16/32 formatter + writer (512-byte sectors)."""

    def __init__(self, bits: int = 32, clusters: int = 3000, spc: int = 1) -> None:
        self.bits = bits
        self.spc = spc
        self.cs = SECTOR * spc
        self.reserved = 32 if bits == 32 else 1
        self.root_entries = 0 if bits == 32 else 512
        entries = clusters + 2
        self.fat_sectors = -(-(entries * bits // 8 + 2) // SECTOR)
        self.root_sectors = self.root_entries * 32 // SECTOR
        meta = self.reserved + 2 * self.fat_sectors + self.root_sectors
        self.total_sectors = meta + clusters * spc
        self.data_start = meta * SECTOR
        self.clusters = clusters
        self.fat = [0] * entries
        self.fat[0] = {12: 0xFF8, 16: 0xFFF8, 32: 0x0FFFFFF8}[bits]
        self.fat[1] = self.eoc
        self.data: dict[int, bytes] = {}
        self.dirs: dict[int, list[bytes]] = {0: []}
        self.dir_clusters: dict[int, list[int]] = {}
        self._tail = 1
        if bits == 32:
            root = self.alloc(4)
            self.chain(root)
            self.root = root[0]
            self.dirs = {self.root: []}
            self.dir_clusters[self.root] = root
        else:
            self.root = 0

    @property
    def eoc(self) -> int:
        return {12: 0xFFF, 16: 0xFFFF, 32: 0x0FFFFFFF}[self.bits]

    # clusters
    def alloc(self, n: int, start: int | None = None) -> list[int]:
        cur = start or 2
        out: list[int] = []
        while len(out) < n:
            if self.fat[cur] == 0 and cur not in out:
                out.append(cur)
            cur += 1
        return out

    def chain(self, clusters: list[int]) -> None:
        for a, b in itertools.pairwise(clusters):
            self.fat[a] = b
        self.fat[clusters[-1]] = self.eoc

    def offset(self, cluster: int) -> int:
        return self.data_start + (cluster - 2) * self.cs

    def write(self, clusters: list[int], payload: bytes) -> None:
        for i, clus in enumerate(clusters):
            self.data[clus] = payload[i * self.cs : (i + 1) * self.cs]

    # entries
    def _entry(self, short: bytes, attr: int, cluster: int, size: int, case: int = 0) -> bytes:
        e = bytearray(32)
        e[0:11] = short
        e[0x0B] = attr
        e[0x0C] = case
        struct.pack_into("<H", e, 0x14, cluster >> 16 if self.bits == 32 else 0)
        struct.pack_into("<H", e, 0x1A, cluster & 0xFFFF)
        struct.pack_into("<H", e, 0x16, (14 << 11) | (30 << 5))  # 14:30:00
        struct.pack_into("<H", e, 0x18, ((2004 - 1980) << 9) | (7 << 5) | 15)  # 2004-07-15
        struct.pack_into("<I", e, 0x1C, size)
        return bytes(e)

    def _add(
        self,
        parent: int,
        name: str,
        attr: int,
        cluster: int,
        size: int,
        deleted: bool = False,
        case: int = 0,
    ) -> list[bytes]:
        short, needs_lfn = _short_name(name, self._tail)
        if needs_lfn:
            self._tail += 1
        entries = _lfn_entries(name, _lfn_checksum(short)) if needs_lfn else []
        entries.append(self._entry(short, attr, cluster, size, case))
        if deleted:
            entries = [b"\xe5" + e[1:] for e in entries]
        self.dirs[parent].extend(entries)
        return entries

    def delete_dir(self, parent: int, first: int) -> None:
        """Delete a folder the way Windows does: entry marked, chain freed."""
        entries = self.dirs[parent]
        for i, e in enumerate(entries):
            if e[0x0B] == 0x10 and struct.unpack_from("<H", e, 0x1A)[0] == first & 0xFFFF:
                j = i
                while j > 0 and entries[j - 1][0x0B] == 0x0F:
                    j -= 1
                for k in range(j, i + 1):
                    entries[k] = b"\xe5" + entries[k][1:]
        for c in self.dir_clusters[first]:
            self.fat[c] = 0

    def mkdir(self, parent: int, name: str) -> int:
        clusters = self.alloc(4)
        self.chain(clusters)
        first = clusters[0]
        self.dir_clusters[first] = clusters
        dot = self._entry(b".          ", 0x10, first, 0)
        dotdot = self._entry(b"..         ", 0x10, parent, 0)
        self.dirs[first] = [dot, dotdot]
        self._add(parent, name, 0x10, first, 0)
        return first

    def add_file(
        self,
        parent: int,
        name: str,
        payload: bytes,
        *,
        clusters: list[int] | None = None,
        deleted: bool = False,
        clear_high: bool = False,
        case: int = 0,
    ) -> list[int]:
        n = max(1, -(-len(payload) // self.cs))
        clusters = clusters or self.alloc(n)
        self.chain(clusters)
        self.write(clusters, payload)
        start = clusters[0] & 0xFFFF if clear_high else clusters[0]
        self._add(parent, name, 0x20, start, len(payload), deleted=deleted, case=case)
        if deleted:
            for c in clusters:
                self.fat[c] = 0
        return clusters

    # image
    def _pack_fat(self) -> bytes:
        if self.bits == 32:
            raw = b"".join(struct.pack("<I", v) for v in self.fat)
        elif self.bits == 16:
            raw = b"".join(struct.pack("<H", v) for v in self.fat)
        else:
            buf = bytearray()
            for i in range(0, len(self.fat), 2):
                a = self.fat[i]
                b = self.fat[i + 1] if i + 1 < len(self.fat) else 0
                buf += bytes([a & 0xFF, ((a >> 8) & 0x0F) | ((b & 0x0F) << 4), b >> 4])
            raw = bytes(buf)
        return raw.ljust(self.fat_sectors * SECTOR, b"\x00")

    def build(self) -> bytes:
        img = bytearray(self.total_sectors * SECTOR)
        bs = bytearray(SECTOR)
        bs[0:3] = b"\xeb\x58\x90"
        bs[3:11] = b"LUMINA  "
        struct.pack_into(
            "<HBHBHH",
            bs,
            0x0B,
            SECTOR,
            self.spc,
            self.reserved,
            2,
            self.root_entries,
            self.total_sectors if self.total_sectors < 65536 else 0,
        )
        bs[0x15] = 0xF8
        if self.bits == 32:
            struct.pack_into("<I", bs, 0x20, self.total_sectors)
            struct.pack_into("<I", bs, 0x24, self.fat_sectors)
            struct.pack_into("<I", bs, 0x2C, self.root)
            bs[0x52:0x5A] = b"FAT32   "
        else:
            struct.pack_into("<H", bs, 0x16, self.fat_sectors)
            if self.total_sectors >= 65536:
                struct.pack_into("<I", bs, 0x20, self.total_sectors)
            bs[0x36:0x3E] = b"FAT12   " if self.bits == 12 else b"FAT16   "
        bs[510:512] = b"\x55\xaa"
        img[0:SECTOR] = bs
        fat = self._pack_fat()
        for k in range(2):
            pos = (self.reserved + k * self.fat_sectors) * SECTOR
            img[pos : pos + len(fat)] = fat
        for first, entries in self.dirs.items():
            raw = b"".join(entries)
            if first == 0:
                pos = (self.reserved + 2 * self.fat_sectors) * SECTOR
                img[pos : pos + len(raw)] = raw
                continue
            for i, clus in enumerate(self.dir_clusters[first]):
                part = raw[i * self.cs : (i + 1) * self.cs]
                off = self.offset(clus)
                img[off : off + len(part)] = part
        for clus, payload in self.data.items():
            off = self.offset(clus)
            img[off : off + len(payload)] = payload
        return bytes(img)


# ── Disk builders ─────────────────────────────────────────────────────────────


def _mbr_slot(sector: bytearray, slot: int, ptype: int, lba: int, count: int) -> None:
    base = 0x1BE + slot * 16
    sector[base + 4] = ptype
    struct.pack_into("<II", sector, base + 8, lba, count)


def make_mbr_disk(
    volumes: list[tuple[int, bytes, int]],
    logical: list[tuple[int, bytes, int]] = (),
    ext_lba: int = 0,
    size_sectors: int | None = None,
) -> bytes:
    """volumes/logical: (start_lba, volume_bytes, type)."""
    end = max([lba + len(v) // SECTOR for lba, v, _ in [*volumes, *logical]] + [64])
    disk = bytearray((size_sectors or end + 8) * SECTOR)
    mbr = bytearray(SECTOR)
    mbr[0:2] = b"\x33\xc0"
    for slot, (lba, vol, ptype) in enumerate(volumes):
        _mbr_slot(mbr, slot, ptype, lba, len(vol) // SECTOR)
        disk[lba * SECTOR : lba * SECTOR + len(vol)] = vol
    if logical:
        _mbr_slot(mbr, len(volumes), 0x0F, ext_lba, end - ext_lba)
        ebr_lba = ext_lba
        for k, (lba, vol, ptype) in enumerate(logical):
            ebr = bytearray(SECTOR)
            _mbr_slot(ebr, 0, ptype, lba - ebr_lba, len(vol) // SECTOR)
            if k + 1 < len(logical):
                next_ebr = logical[k + 1][0] - 1
                _mbr_slot(ebr, 1, 0x05, next_ebr - ext_lba, 1)
            ebr[510:512] = b"\x55\xaa"
            disk[ebr_lba * SECTOR : (ebr_lba + 1) * SECTOR] = ebr
            disk[lba * SECTOR : lba * SECTOR + len(vol)] = vol
            if k + 1 < len(logical):
                ebr_lba = logical[k + 1][0] - 1
    mbr[510:512] = b"\x55\xaa"
    disk[0:SECTOR] = mbr
    return bytes(disk)


def _open(data: bytes) -> tuple[int, str]:
    fd, path = tempfile.mkstemp(suffix=".img")
    os.write(fd, data)
    return fd, path


@pytest.fixture
def image():
    opened: list[tuple[int, str]] = []

    def _make(data: bytes) -> tuple[int, str]:
        fd, path = _open(data)
        opened.append((fd, path))
        return fd, path

    yield _make
    for fd, path in opened:
        os.close(fd)
        os.unlink(path)


def _enumerate(parser) -> list[dict]:
    found: list[dict] = []
    parser.enumerate_files(lambda: False, lambda _p: None, found.append)
    return found


def _read_back(fd: int, info: dict) -> bytes:
    ranges, keep = plan_reads(info)
    data = b"".join(iter_file_bytes(fd, ranges))
    assert len(data) == keep
    return data


def _by_name(found: list[dict]) -> dict[str, dict]:
    return {f["name"]: f for f in found}


# ── Partition tables ──────────────────────────────────────────────────────────


class TestPartitionTable:
    def test_primary_partitions(self, image):
        a = FatVolume(32).build()
        b = FatVolume(16, clusters=5000, spc=1).build()
        b_lba = 63 + len(a) // SECTOR
        fd, _ = image(make_mbr_disk([(63, a, 0x0C), (b_lba, b, 0x06)]))
        parts = read_partition_table(fd)
        assert [(p.index, p.start, p.type_code) for p in parts] == [
            (1, 63 * SECTOR, "0x0C"),
            (2, b_lba * SECTOR, "0x06"),
        ]

    def test_logical_partitions_in_extended(self, image):
        a = FatVolume(32).build()
        b = FatVolume(16, clusters=5000).build()
        c = FatVolume(16, clusters=5000).build()
        ext = 63 + len(a) // SECTOR
        b_lba = ext + 63
        c_lba = b_lba + len(b) // SECTOR + 63
        disk = make_mbr_disk(
            [(63, a, 0x0C)], logical=[(b_lba, b, 0x06), (c_lba, c, 0x0E)], ext_lba=ext
        )
        fd, _ = image(disk)
        parts = read_partition_table(fd)
        assert [p.start // SECTOR for p in parts] == [63, b_lba, c_lba]
        assert [p.index for p in parts] == [1, 2, 3]

    def test_gpt(self, image):
        vol = FatVolume(32).build()
        start = 2048
        disk = bytearray((start + len(vol) // SECTOR + 40) * SECTOR)
        mbr = bytearray(SECTOR)
        _mbr_slot(mbr, 0, 0xEE, 1, len(disk) // SECTOR - 1)
        mbr[510:512] = b"\x55\xaa"
        disk[0:SECTOR] = mbr
        hdr = bytearray(SECTOR)
        hdr[0:8] = b"EFI PART"
        struct.pack_into("<QII", hdr, 72, 2, 128, 128)
        disk[SECTOR : 2 * SECTOR] = hdr
        entry = bytearray(128)
        entry[0:16] = bytes.fromhex("A2A0D0EBE5B9334487C068B6B72699C7")
        struct.pack_into("<QQ", entry, 32, start, start + len(vol) // SECTOR - 1)
        disk[2 * SECTOR : 2 * SECTOR + 128] = entry
        disk[start * SECTOR : start * SECTOR + len(vol)] = vol
        fd, path = image(bytes(disk))
        parts = read_partition_table(fd)
        assert len(parts) == 1 and parts[0].scheme == "GPT" and parts[0].start == start * SECTOR
        assert parts[0].type_code == "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
        assert isinstance(detect_fs(path, fd), VolumeSet)

    def test_volume_boot_sector_is_not_a_partition_table(self, image):
        fd, _ = image(FatVolume(32).build())
        assert read_partition_table(fd) == []

    def test_no_signature(self, image):
        fd, _ = image(bytes(4096))
        assert read_partition_table(fd) == []


# ── detect_fs on whole disks ──────────────────────────────────────────────────


class TestDetectOnDisk:
    def test_plain_volume_still_returns_plain_parser(self, image):
        fd, path = image(FatVolume(32).build())
        parser = detect_fs(path, fd)
        assert type(parser) is FAT32Parser

    def test_fat32_partition_at_sector_63(self, image):
        vol = FatVolume(32)
        photos = vol.mkdir(vol.root, "Mes photos")
        jpg = _jpeg(5000, 1)
        vol.add_file(photos, "Plage avec mamie.jpg", jpg)
        fd, path = image(make_mbr_disk([(63, vol.build(), 0x0C)]))

        parser = detect_fs(path, fd)
        assert isinstance(parser, VolumeSet) and parser.name == "FAT32"
        (info,) = _enumerate(parser)
        assert info["mft_path"] == "/Mes photos/Plage avec mamie.jpg"  # one volume: no prefix
        assert info["partition"] == 1
        assert info["offset"] == 63 * SECTOR + vol.offset(info_cluster(vol, jpg))
        assert info["size_bytes"] == len(jpg) and info["size_kb"] == 5
        assert info["modified"] == "2004-07-15T14:30:00"
        assert _read_back(fd, info) == jpg

    def test_two_partitions_get_prefixed_paths(self, image):
        a = FatVolume(32)
        a.add_file(a.root, "A.JPG", _jpeg(1500, 2))
        b = FatVolume(16, clusters=5000)
        b.add_file(b.root, "Noël 2003.jpg", _jpeg(2500, 3))
        a_img = a.build()
        fd, path = image(
            make_mbr_disk([(63, a_img, 0x0C), (63 + len(a_img) // SECTOR, b.build(), 0x06)])
        )
        parser = detect_fs(path, fd)
        assert parser.name == "FAT32+FAT16"
        found = _by_name(_enumerate(parser))
        assert found["A.JPG"]["mft_path"] == "/Partition 1 (FAT32)/A.JPG"
        assert found["Noël 2003.jpg"]["mft_path"] == "/Partition 2 (FAT16)/Noël 2003.jpg"
        assert found["Noël 2003.jpg"]["fs"] == "FAT16"
        assert _read_back(fd, found["Noël 2003.jpg"]) == _jpeg(2500, 3)

    def test_damaged_mbr_falls_back_to_sector_63(self, image):
        vol = FatVolume(32)
        vol.add_file(vol.root, "PHOTO.JPG", _jpeg(1000, 4))
        disk = bytearray(make_mbr_disk([(63, vol.build(), 0x0C)]))
        disk[0:SECTOR] = bytes(SECTOR)  # sector 0 unreadable / wiped
        fd, path = image(bytes(disk))
        parser = detect_fs(path, fd)
        assert isinstance(parser, VolumeSet)
        (info,) = _enumerate(parser)
        assert _read_back(fd, info) == _jpeg(1000, 4)

    def test_unknown_disk_returns_none(self, image):
        fd, path = image(bytes(256 * 1024))
        assert detect_fs(path, fd) is None


def info_cluster(vol: FatVolume, payload: bytes) -> int:
    for clus, data in vol.data.items():
        if payload.startswith(data) and len(data) == min(vol.cs, len(payload)):
            return clus
    raise AssertionError("payload not written")


# ── FAT records ───────────────────────────────────────────────────────────────


class TestFatRecords:
    def _parse(self, image, vol: FatVolume) -> tuple[int, dict[str, dict]]:
        fd, path = image(vol.build())
        parser = detect_fs(path, fd)
        assert parser is not None
        return fd, _by_name(_enumerate(parser))

    def test_fragmented_active_file_comes_out_whole(self, image):
        vol = FatVolume(32)
        payload = _jpeg(3000, 5)  # 6 clusters
        clusters = [40, 41, 90, 91, 92, 60]
        vol.add_file(vol.root, "FRAG.JPG", payload, clusters=clusters)
        fd, found = self._parse(image, vol)
        info = found["FRAG.JPG"]
        assert info["data_runs"] == [
            (vol.offset(40), 1024),
            (vol.offset(90), 1536),
            (vol.offset(60), 3000 - 2560),
        ]
        assert _read_back(fd, info) == payload
        assert info["integrity"] == 85

    def test_deleted_file_keeps_its_long_name(self, image):
        vol = FatVolume(32)
        payload = _jpeg(2000, 6)
        vol.add_file(vol.root, "souvenir de Noël.jpg", payload, deleted=True)
        fd, found = self._parse(image, vol)
        info = found["souvenir de Noël.jpg"]
        assert info["deleted"] is True
        assert info["integrity"] == 80  # clusters free + JPEG header present
        assert _read_back(fd, info) == payload
        assert claimed_runs(info) == info["data_runs"]

    def test_deleted_short_name_loses_first_letter(self, image):
        vol = FatVolume(32)
        vol.add_file(vol.root, "PHOTO.JPG", _jpeg(700, 7), deleted=True)
        _, found = self._parse(image, vol)
        assert "_HOTO.JPG" in found

    def test_deleted_file_overwritten_is_flagged_and_not_claimed(self, image):
        vol = FatVolume(32)
        old = vol.add_file(vol.root, "OLD.JPG", _jpeg(1500, 8), deleted=True)
        # A newer file now owns those clusters.
        vol.add_file(vol.root, "NEW.BIN", bytes(range(256)) * 6, clusters=old)
        _, found = self._parse(image, vol)
        info = found["_LD.JPG"]
        assert info["integrity"] == 25
        assert claimed_runs(info) == []

    def test_deleted_file_with_wrong_header_is_low(self, image):
        vol = FatVolume(32)
        vol.add_file(vol.root, "GONE.JPG", b"not a jpeg at all" * 50, deleted=True)
        _, found = self._parse(image, vol)
        assert found["_ONE.JPG"]["integrity"] == 25

    def test_deleted_file_with_cleared_high_word(self, image):
        vol = FatVolume(32, clusters=70000)
        payload = _jpeg(900, 9)
        target = [65536 + 50, 65536 + 51]
        vol.add_file(vol.root, "HIGH.JPG", payload, clusters=target, deleted=True, clear_high=True)
        fd, found = self._parse(image, vol)
        info = found["_IGH.JPG"]
        assert info["offset"] == vol.offset(target[0])
        assert _read_back(fd, info) == payload

    def test_stale_long_name_is_ignored(self, image):
        vol = FatVolume(32)
        vol.add_file(vol.root, "REAL.JPG", _jpeg(600, 10))
        # Put a long-name entry whose checksum belongs to another short name
        # in front of the real entry.
        stale = _lfn_entries("Wrong name.jpg", _lfn_checksum(b"OTHER   JPG"))
        vol.dirs[vol.root] = stale + vol.dirs[vol.root]
        _, found = self._parse(image, vol)
        assert "REAL.JPG" in found and "Wrong name.jpg" not in found

    def test_long_name_spanning_entries(self, image):
        vol = FatVolume(32)
        name = "Anniversaire de mamie 2001 - salon.jpg"  # 38 chars: 3 LFN entries
        vol.add_file(vol.root, name, _jpeg(800, 11))
        _, found = self._parse(image, vol)
        assert name in found

    def test_lowercase_short_name_flags(self, image):
        vol = FatVolume(32)
        vol.add_file(vol.root, "IMG01.JPG", _jpeg(500, 12), case=0x18)
        _, found = self._parse(image, vol)
        assert "img01.jpg" in found

    def test_deleted_directory_is_walked(self, image):
        vol = FatVolume(32)
        folder = vol.mkdir(vol.root, "Vieux dossier")
        payload = _jpeg(1200, 13)
        vol.add_file(folder, "photo de classe.jpg", payload, deleted=True)
        vol.delete_dir(vol.root, folder)
        fd, found = self._parse(image, vol)
        info = found["photo de classe.jpg"]
        assert info["mft_path"] == "/Vieux dossier/photo de classe.jpg"
        assert _read_back(fd, info) == payload

    def test_files_in_deleted_directory_are_deleted(self, image):
        """Entries left unmarked inside a deleted folder (and its subfolders)."""
        vol = FatVolume(32)
        folder = vol.mkdir(vol.root, "Vieux dossier")
        inner = vol.mkdir(folder, "Sous dossier")
        vol.add_file(folder, "a.jpg", _jpeg(900, 16))
        vol.add_file(inner, "b.jpg", _jpeg(900, 17))
        vol.add_file(vol.root, "garde.jpg", _jpeg(900, 18))
        vol.delete_dir(vol.root, folder)
        _, found = self._parse(image, vol)
        assert found["a.jpg"].get("deleted") is True
        assert found["b.jpg"]["mft_path"] == "/Vieux dossier/Sous dossier/b.jpg"
        assert found["b.jpg"].get("deleted") is True
        assert found["b.jpg"]["integrity"] == 85  # its chain is intact
        assert "deleted" not in found["garde.jpg"]

    def test_reused_deleted_directory_is_skipped(self, image):
        vol = FatVolume(32)
        folder = vol.mkdir(vol.root, "Vieux dossier")
        vol.add_file(folder, "photo.jpg", _jpeg(600, 14), deleted=True)
        vol.delete_dir(vol.root, folder)
        # The folder's cluster now belongs to a regular file.
        vol.add_file(vol.root, "DATA.BIN", b"\x01" * 2048, clusters=vol.dir_clusters[folder])
        _, found = self._parse(image, vol)
        assert not any("Vieux dossier" in f["mft_path"] for f in found.values())

    def test_empty_files_are_skipped(self, image):
        vol = FatVolume(32)
        vol._add(vol.root, "EMPTY.TXT", 0x20, 0, 0)
        _, found = self._parse(image, vol)
        assert found == {}

    def test_unsafe_names_are_neutralised(self, image):
        vol = FatVolume(32)
        vol.add_file(vol.root, "a/../b.jpg", _jpeg(500, 15))
        _, found = self._parse(image, vol)
        assert "a_.._b.jpg" in found


class TestFat16And12:
    def test_fat16_root_and_subdir(self, image):
        vol = FatVolume(16, clusters=6000, spc=2)
        sub = vol.mkdir(vol.root, "DCIM")
        payload = _jpeg(5000, 16)
        vol.add_file(sub, "DSC00001.JPG", payload, clusters=vol.alloc(5)[::-1])  # backwards
        vol.add_file(vol.root, "readme.txt", b"hello" * 100)
        fd, path = image(vol.build())
        parser = detect_fs(path, fd)
        assert type(parser) is FAT16Parser and parser.name == "FAT16"
        found = _by_name(_enumerate(parser))
        assert found["DSC00001.JPG"]["mft_path"] == "/DCIM/DSC00001.JPG"
        assert found["DSC00001.JPG"]["source"] == "fat16"
        assert _read_back(fd, found["DSC00001.JPG"]) == payload
        assert _read_back(fd, found["readme.txt"]) == b"hello" * 100

    def test_fat12_card(self, image):
        vol = FatVolume(12, clusters=2000)
        payload = _jpeg(3000, 17)
        vol.add_file(vol.root, "IMG_0001.JPG", payload, clusters=[10, 11, 3, 4, 5, 6])
        fd, path = image(vol.build())
        parser = detect_fs(path, fd)
        assert parser is not None and parser.name == "FAT12"
        (info,) = _enumerate(parser)
        assert _read_back(fd, info) == payload

    def test_fat32_volume_is_not_fat16(self, image):
        fd, path = image(FatVolume(32).build())
        assert FAT16Parser(path, fd).probe() is False


# ── Extraction helpers ────────────────────────────────────────────────────────


class TestExtractionHelpers:
    def test_read_aligned_unaligned_window(self, image):
        data = bytes(i & 0xFF for i in range(4096))
        fd, _ = image(data)
        assert read_aligned(fd, 1000, 100) == data[1000:1100]
        assert read_aligned(fd, 4000, 500) == data[4000:]  # source ends

    def test_plan_reads_carved_file(self):
        ranges, keep = plan_reads({"offset": 4096, "size_kb": 3, "size_bytes": 2500})
        assert ranges == [(4096, 2500)] and keep == 2500

    def test_plan_reads_carved_without_exact_size(self):
        assert plan_reads({"offset": 512, "size_kb": 2, "source": "carver"}) == (
            [(512, 2048)],
            2048,
        )

    def test_plan_reads_filesystem_runs(self):
        info = {
            "source": "mft",
            "size_kb": 3,
            "size_bytes": 2100,
            "data_runs": [(8192, 1024), (65536, 4096)],
        }
        assert plan_reads(info) == ([(8192, 1024), (65536, 1076)], 2100)

    def test_relpath_keeps_folders_for_filesystem_files(self):
        info = {
            "name": "photo.jpg",
            "source": "fat32",
            "mft_path": "/Partition 1 (FAT32)/Mes images/../photo.jpg",
        }
        assert recovery_relpath(info) == os.path.join(
            "Partition 1 (FAT32)", "Mes images", "photo.jpg"
        )

    def test_relpath_flat_for_carved_files(self):
        assert recovery_relpath({"name": "f00001.jpg", "source": "carver"}) == "f00001.jpg"

    def test_relpath_neutralises_reserved_names(self):
        assert recovery_relpath({"name": "CON.txt"}) == "_CON.txt"
        assert recovery_relpath({"name": "../../x.jpg"}) == "_.._x.jpg"

    def test_unique_path(self, tmp_path):
        target = tmp_path / "a.jpg"
        assert unique_path(str(target)) == str(target)
        target.write_bytes(b"x")
        assert unique_path(str(target)) == str(tmp_path / "a (2).jpg")
        (tmp_path / "a (2).jpg").write_bytes(b"x")
        assert unique_path(str(target)) == str(tmp_path / "a (3).jpg")


# ── CLI end to end ────────────────────────────────────────────────────────────


class TestCliOnDiskImage:
    def test_quick_scan_then_recover_keeps_folders(self, tmp_path):
        from app.cli.main import _recover_files, _run_scan_sync

        vol = FatVolume(32)
        folder = vol.mkdir(vol.root, "Vacances été 2004")
        payload = _jpeg(4000, 20)
        vol.add_file(folder, "Plage.jpg", payload, clusters=[50, 51, 52, 30, 31, 32, 33, 34])
        disk = tmp_path / "maxtor.img"
        disk.write_bytes(make_mbr_disk([(63, vol.build(), 0x0C)]))

        files, interrupted = _run_scan_sync(
            str(disk), "quick", "python", None, 0, None, False, True, False
        )
        assert not interrupted
        assert [f["mft_path"] for f in files] == ["/Vacances été 2004/Plage.jpg"]

        out = tmp_path / "out"
        recovered = _recover_files(files, str(out), True, str(disk))
        assert len(recovered) == 1
        assert (out / "Vacances été 2004" / "Plage.jpg").read_bytes() == payload
