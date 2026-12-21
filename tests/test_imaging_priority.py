"""Imaging: the files pass copies the photos and videos of a disk first."""

from __future__ import annotations

import itertools
import os
import random
from pathlib import Path

import pytest

from app.core import imaging
from app.core.fs_parser import read_aligned
from app.core.imaging import (
    BAD,
    FINISHED,
    NON_TRIED,
    DeviceStalledError,
    DiskImager,
    ImagingProgress,
)
from tests.test_fat_disk_image import FatVolume, make_mbr_disk
from tests.test_imaging import FakeDisk

SECTOR = 512
BLOCK = 4096
PART_LBA = 63


def _blob(size: int, seed: int, head: bytes = b"") -> bytes:
    rnd = random.Random(seed)
    return (head + rnd.randbytes(size))[:size]


class _Disk:
    """MBR + FAT32 disk with photos, a video, a document and other files."""

    def __init__(self, tail_sectors: int = 4000) -> None:
        vol = FatVolume(32, clusters=6000, spc=1)
        photos = vol.mkdir(vol.root, "Photos 2003")
        self.files: dict[str, tuple[bytes, list[int]]] = {}

        def add(parent: int, name: str, payload: bytes, **kw) -> None:
            clusters = vol.add_file(parent, name, payload, **kw)
            self.files[name] = (payload, clusters)

        add(vol.root, "SYSTEM.DLL", _blob(60_000, 1, b"MZ"))
        add(photos, "Noel.jpg", _blob(40_000, 2, b"\xff\xd8\xff\xe0"))
        add(vol.root, "lettre.doc", _blob(20_000, 3, b"\xd0\xcf\x11\xe0"))
        add(vol.root, "PAGEFILE.SYS", _blob(200_000, 4))
        add(photos, "Vacances.avi", _blob(150_000, 5, b"RIFF"))
        # Fragmented photo: two pieces far apart.
        far = vol.alloc(30, start=5000)
        near = vol.alloc(30, start=2600)
        add(photos, "Mariage.jpg", _blob(30_000, 6, b"\xff\xd8\xff\xe1"), clusters=near + far)
        self.vol = vol
        volume = vol.build()
        self.data = make_mbr_disk(
            [(PART_LBA, volume, 0x0C)],
            size_sectors=PART_LBA + len(volume) // SECTOR + tail_sectors,
        )
        # Free tail filled with noise, so a wrong copy cannot pass for zeros.
        tail_at = (PART_LBA * SECTOR) + len(volume)
        self.data = self.data[:tail_at] + _blob(len(self.data) - tail_at, 99)

    def spans(self, name: str) -> list[tuple[int, int]]:
        """Absolute byte spans of a file (one per cluster)."""
        payload, clusters = self.files[name]
        out = []
        left = len(payload)
        for c in clusters:
            if left <= 0:
                break
            start = PART_LBA * SECTOR + self.vol.offset(c)
            n = min(self.vol.cs, left)
            out.append((start, start + n))
            left -= n
        return out

    def sectors(self, name: str) -> list[int]:
        return sorted({a // SECTOR for a, _ in self.spans(name)})


def _imager(tmp_path: Path, disk: FakeDisk, **kw) -> DiskImager:
    kw.setdefault("block_size", BLOCK)
    kw.setdefault("sector_size", SECTOR)
    kw.setdefault("read_timeout_s", 5.0)
    kw.setdefault("priority_files", True)
    return DiskImager("fake", tmp_path / "disk.img", reader=disk, **kw)


def _stop_after_files(imager: DiskImager):
    return lambda: imager._phase == "copy"


def _image(tmp_path: Path) -> bytes:
    return (tmp_path / "disk.img").read_bytes()


MEDIA = ("Noel.jpg", "Vacances.avi", "Mariage.jpg")
OTHERS = ("SYSTEM.DLL", "PAGEFILE.SYS")


@pytest.fixture
def no_merge(monkeypatch):
    """On this small disk every file is within the merge gap of another."""
    monkeypatch.setattr(imaging, "_MERGE_GAP", 0)


class TestFilesFirst:
    def test_media_and_documents_copied_before_the_rest(self, tmp_path, no_merge):
        d = _Disk()
        disk = FakeDisk(d.data)
        imager = _imager(tmp_path, disk)
        result = imager.run(stop_flag=_stop_after_files(imager))
        assert result.stopped
        img = _image(tmp_path)
        rm = imager.map
        for name in (*MEDIA, "lettre.doc"):
            for a, b in d.spans(name):
                assert img[a:b] == d.data[a:b], name
                assert {st for _, _, st in rm.segments(a, b)} == {FINISHED}, name
        for name in OTHERS:
            statuses = {st for a, b in d.spans(name) for _, _, st in rm.segments(a, b)}
            assert NON_TRIED in statuses, name
        # Most of the disk is still to copy: only the files that matter were read.
        assert rm.total(NON_TRIED) > len(d.data) // 2

    def test_photos_read_before_documents(self, tmp_path, no_merge):
        d = _Disk()
        disk = FakeDisk(d.data)
        imager = _imager(tmp_path, disk)
        imager.run(stop_flag=_stop_after_files(imager))

        def first_read(name: str) -> int:
            a, b = d.spans(name)[0]
            return next(i for i, (o, n) in enumerate(disk.reads) if o < b and o + n > a)

        assert max(first_read(n) for n in MEDIA) < first_read("lettre.doc")

    def test_nothing_is_read_twice(self, tmp_path):
        d = _Disk()
        disk = FakeDisk(d.data)
        imager = _imager(tmp_path, disk)
        result = imager.run()
        assert result.completed
        assert _image(tmp_path) == d.data
        reads = sorted(disk.reads)
        for (a, n), (b, _) in itertools.pairwise(reads):
            assert a + n <= b, "a byte of the disk was read twice"

    def test_progress_reports_media(self, tmp_path):
        d = _Disk()
        imager = _imager(tmp_path, FakeDisk(d.data))
        seen: list[ImagingProgress] = []
        imager.run(progress_cb=seen.append, stop_flag=_stop_after_files(imager))
        last = seen[-1]
        assert last.media_files == 3
        expected = sum(b - a for n in MEDIA for a, b in d.spans(n))
        # Spans are widened to whole sectors.
        assert expected <= last.media_bytes < expected + 3 * SECTOR
        assert last.media_saved == last.media_bytes
        assert {p.phase for p in seen} >= {"files_scan", "files"}


class TestDamagedDisk:
    def test_bad_sector_in_a_photo_is_split_in_the_files_pass(self, tmp_path):
        d = _Disk()
        bad = d.sectors("Vacances.avi")[100]
        disk = FakeDisk(d.data, bad={bad})
        imager = _imager(tmp_path, disk)
        imager.run(stop_flag=_stop_after_files(imager))
        rm = imager.map
        assert rm.status_at(bad * SECTOR) == BAD
        img = _image(tmp_path)
        for a, b in d.spans("Vacances.avi"):
            if a // SECTOR != bad:
                assert img[a:b] == d.data[a:b]
                assert rm.status_at(a) == FINISHED

    def test_bad_sector_in_the_allocation_table(self, tmp_path):
        d = _Disk()
        fat_sector = PART_LBA + d.vol.reserved + 3  # far from the photos' entries
        disk = FakeDisk(d.data, bad={fat_sector})
        imager = _imager(tmp_path, disk)
        result = imager.run()
        assert not result.completed or result.bad == SECTOR
        assert imager.map.status_at(fat_sector * SECTOR) == BAD
        img = _image(tmp_path)
        for name in MEDIA:
            for a, b in d.spans(name):
                assert img[a:b] == d.data[a:b], name

    def test_whole_run_gives_the_same_image_as_without_the_files_pass(self, tmp_path):
        d = _Disk()
        bad = {d.sectors("Noel.jpg")[5], d.sectors("PAGEFILE.SYS")[50], len(d.data) // SECTOR - 9}
        out = {}
        for flag in (True, False):
            folder = tmp_path / str(flag)
            folder.mkdir()
            imager = _imager(folder, FakeDisk(d.data, bad=bad), priority_files=flag)
            result = imager.run()
            assert result.completed
            assert result.bad == len(bad) * SECTOR
            out[flag] = _image(folder)
        assert out[True] == out[False]

    def test_disk_that_stops_answering_during_the_walk(self, tmp_path):
        d = _Disk()
        fat_at = (PART_LBA + d.vol.reserved) * SECTOR
        disk = FakeDisk(d.data, hang_at=fat_at)
        imager = _imager(tmp_path, disk, read_timeout_s=0.3)
        try:
            with pytest.raises(DeviceStalledError):
                imager.run()
        finally:
            disk.release.set()
        assert (tmp_path / "disk.img.map.json").exists()


class TestOtherSources:
    def test_disk_without_filesystem_is_copied_normally(self, tmp_path):
        data = _blob(256 * 1024, 7)
        disk = FakeDisk(data)
        imager = _imager(tmp_path, disk)
        result = imager.run()
        assert result.completed
        assert _image(tmp_path) == data

    def test_resume_reads_the_filesystem_from_the_image(self, tmp_path):
        d = _Disk()
        first = _imager(tmp_path, FakeDisk(d.data), priority_files=False)
        limit = (PART_LBA + 200) * SECTOR  # boot sector + FATs copied

        first.run(stop_flag=lambda: first._position >= limit)
        done = list(first.map.iter_status(FINISHED))
        assert done

        disk = FakeDisk(d.data)
        second = _imager(tmp_path, disk)
        second.run(stop_flag=_stop_after_files(second))
        for o, n in disk.reads:
            for a, b in done:
                assert o + n <= a or o >= b, "re-read a part already in the image"
        img = _image(tmp_path)
        for name in MEDIA:
            for a, b in d.spans(name):
                assert img[a:b] == d.data[a:b], name


class TestReadAligned:
    def test_accepts_a_source_object(self):
        data = bytes(range(256)) * 8

        class Src:
            calls: list[tuple[int, int]] = []

            def read_at(self, offset: int, length: int) -> bytes:
                self.calls.append((offset, length))
                return data[offset : offset + length]

        src = Src()
        assert read_aligned(src, 700, 10) == data[700:710]
        assert src.calls == [(512, 512)]

    def test_file_descriptor_still_works(self, tmp_path):
        p = tmp_path / "f.bin"
        p.write_bytes(bytes(range(256)) * 8)
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            assert read_aligned(fd, 700, 10) == p.read_bytes()[700:710]
        finally:
            os.close(fd)
