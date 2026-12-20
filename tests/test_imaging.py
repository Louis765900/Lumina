"""Tests for app.core.imaging (ddrescue-style disk imager)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from app.core.disk_detector import list_linux_block_devices, parse_windows_physical
from app.core.imaging import (
    BAD,
    FINISHED,
    NON_TRIED,
    NON_TRIMMED,
    DeviceStalledError,
    DiskImager,
    ImagingError,
    RangeMap,
    check_destination,
    default_map_path,
)
from app.core.platform import device_size

SECTOR = 512
BLOCK = 4096


class FakeDisk:
    """In-memory disk with permanently bad, flaky and hanging sectors."""

    def __init__(self, data: bytes, bad=(), flaky=None, hang_at: int | None = None):
        self.data = data
        self.size = len(data)
        self.bad = set(bad)
        self.flaky = dict(flaky or {})
        self.hang_at = hang_at
        self.release = threading.Event()
        self.reads: list[tuple[int, int]] = []
        self.closed = False

    def read_at(self, offset: int, length: int) -> bytes:
        self.reads.append((offset, length))
        first, last = offset // SECTOR, (offset + length - 1) // SECTOR
        if self.hang_at is not None and first <= self.hang_at // SECTOR <= last:
            self.release.wait(5)
            raise OSError("device gone")
        for s in range(first, last + 1):
            if s in self.bad:
                raise OSError(f"bad sector {s}")
            if self.flaky.get(s, 0) > 0:
                self.flaky[s] -= 1
                raise OSError(f"flaky sector {s}")
        return self.data[offset:offset + length]

    def close(self) -> None:
        self.closed = True


def _pattern(size: int) -> bytes:
    return bytes((i * 7 + i // 251) % 256 for i in range(size))


def _imager(tmp_path: Path, disk: FakeDisk, **kw) -> DiskImager:
    kw.setdefault("block_size", BLOCK)
    kw.setdefault("sector_size", SECTOR)
    kw.setdefault("read_timeout_s", 5.0)
    return DiskImager("fake", tmp_path / "disk.img", reader=disk, **kw)


def _expected(data: bytes, bad_sectors) -> bytes:
    out = bytearray(data)
    for s in bad_sectors:
        out[s * SECTOR:(s + 1) * SECTOR] = bytes(SECTOR)
    return bytes(out)


# ── RangeMap ──────────────────────────────────────────────────────────────────


class TestRangeMap:
    def test_starts_as_single_non_tried_range(self):
        rm = RangeMap(1000)
        assert rm.ranges() == [(0, 1000, NON_TRIED)]

    def test_set_splits_and_merges(self):
        rm = RangeMap(1000)
        rm.set(100, 100, FINISHED)
        assert rm.ranges() == [(0, 100, NON_TRIED), (100, 200, FINISHED), (200, 1000, NON_TRIED)]
        rm.set(0, 100, FINISHED)
        rm.set(200, 800, FINISHED)
        assert rm.ranges() == [(0, 1000, FINISHED)]

    def test_set_across_several_ranges(self):
        rm = RangeMap(1000)
        rm.set(100, 50, BAD)
        rm.set(300, 50, NON_TRIMMED)
        rm.set(120, 200, FINISHED)
        assert rm.ranges() == [
            (0, 100, NON_TRIED), (100, 120, BAD), (120, 320, FINISHED),
            (320, 350, NON_TRIMMED), (350, 1000, NON_TRIED),
        ]
        assert rm.total(FINISHED) == 200
        assert rm.status_at(110) == BAD

    def test_set_is_clamped_to_size(self):
        rm = RangeMap(100)
        rm.set(90, 50, FINISHED)
        assert rm.ranges() == [(0, 90, NON_TRIED), (90, 100, FINISHED)]

    def test_roundtrip_list(self):
        rm = RangeMap(1000)
        rm.set(10, 20, BAD)
        rm.set(500, 100, FINISHED)
        again = RangeMap.from_list(1000, rm.to_list())
        assert again.ranges() == rm.ranges()

    def test_from_list_rejects_gaps_and_short_maps(self):
        with pytest.raises(ValueError):
            RangeMap.from_list(100, [[0, 50, "+"], [60, 40, "+"]])
        with pytest.raises(ValueError):
            RangeMap.from_list(100, [[0, 50, "+"]])
        with pytest.raises(ValueError):
            RangeMap.from_list(100, [[0, 100, "x"]])


# ── Imaging ───────────────────────────────────────────────────────────────────


class TestDiskImager:
    def test_clean_disk_is_copied_exactly(self, tmp_path):
        data = _pattern(64 * 1024)
        result = _imager(tmp_path, FakeDisk(data)).run()
        assert result.completed and not result.stopped
        assert result.rescued == len(data) and result.bad == 0
        assert (tmp_path / "disk.img").read_bytes() == data
        payload = json.loads(default_map_path(tmp_path / "disk.img").read_text())
        assert payload["ranges"] == [[0, len(data), FINISHED]]

    def test_only_bad_sectors_are_lost(self, tmp_path):
        data = _pattern(64 * 1024)
        bad = {3, 40, 41, 127}
        result = _imager(tmp_path, FakeDisk(data, bad=bad)).run()
        assert result.completed
        assert result.bad == len(bad) * SECTOR
        assert result.rescued == len(data) - len(bad) * SECTOR
        assert (tmp_path / "disk.img").read_bytes() == _expected(data, bad)
        assert result.bad_ranges == [(3 * SECTOR, 4 * SECTOR), (40 * SECTOR, 42 * SECTOR),
                                     (127 * SECTOR, 128 * SECTOR)]

    def test_flaky_sector_is_recovered_on_retry(self, tmp_path):
        data = _pattern(32 * 1024)
        # Fails the big-block read and the sector read, then succeeds on retry.
        disk = FakeDisk(data, flaky={10: 2})
        result = _imager(tmp_path, disk, retries=1).run()
        assert result.completed and result.bad == 0
        assert (tmp_path / "disk.img").read_bytes() == data

    def test_without_retries_flaky_sector_stays_bad(self, tmp_path):
        data = _pattern(32 * 1024)
        result = _imager(tmp_path, FakeDisk(data, flaky={10: 2}), retries=0).run()
        assert result.bad == SECTOR

    def test_slow_reads_still_produce_full_image(self, tmp_path):
        data = _pattern(256 * 1024)
        # Every read counts as "slow": the copy pass keeps skipping and the
        # fill pass must pick up everything that was jumped over.
        result = _imager(tmp_path, FakeDisk(data), slow_read_s=-1.0).run()
        assert result.completed
        assert (tmp_path / "disk.img").read_bytes() == data

    def test_bad_area_is_read_once_per_pass_not_hammered(self, tmp_path):
        data = _pattern(64 * 1024)
        disk = FakeDisk(data, bad={20})
        _imager(tmp_path, disk, retries=2).run()
        sector_reads = [r for r in disk.reads if r == (20 * SECTOR, SECTOR)]
        assert len(sector_reads) == 3  # split + 2 retries

    def test_stop_then_resume_does_not_reread_rescued_data(self, tmp_path):
        data = _pattern(64 * 1024)
        first = FakeDisk(data)
        calls = {"n": 0}

        def stop_after_some():
            calls["n"] += 1
            return calls["n"] > 5

        result = _imager(tmp_path, first).run(stop_flag=stop_after_some)
        assert result.stopped and not result.completed
        assert 0 < result.rescued < len(data)

        second = FakeDisk(data)
        result2 = _imager(tmp_path, second).run()
        assert result2.completed
        assert (tmp_path / "disk.img").read_bytes() == data
        assert sum(n for _, n in second.reads) == len(data) - result.rescued

    def test_stalled_device_raises_and_keeps_map_for_resume(self, tmp_path):
        data = _pattern(64 * 1024)
        hanging = FakeDisk(data, hang_at=40 * 1024)
        with pytest.raises(DeviceStalledError):
            _imager(tmp_path, hanging, read_timeout_s=0.2).run()
        hanging.release.set()
        payload = json.loads(default_map_path(tmp_path / "disk.img").read_text())
        rescued = sum(length for _, length, st in payload["ranges"] if st == FINISHED)
        assert rescued >= 40 * 1024 - BLOCK

        result = _imager(tmp_path, FakeDisk(data)).run()
        assert result.completed
        assert (tmp_path / "disk.img").read_bytes() == data

    def test_resume_with_other_source_size_is_refused(self, tmp_path):
        _imager(tmp_path, FakeDisk(_pattern(16 * 1024))).run()
        with pytest.raises(ImagingError):
            _imager(tmp_path, FakeDisk(_pattern(32 * 1024))).run()

    def test_fresh_run_never_keeps_old_bytes_in_bad_sectors(self, tmp_path):
        data = _pattern(16 * 1024)
        (tmp_path / "disk.img").write_bytes(b"\xAA" * len(data))
        result = _imager(tmp_path, FakeDisk(data, bad={5}), resume=False).run()
        assert result.bad == SECTOR
        assert (tmp_path / "disk.img").read_bytes() == _expected(data, {5})

    def test_progress_callback_reports_final_state(self, tmp_path):
        data = _pattern(16 * 1024)
        seen = []
        _imager(tmp_path, FakeDisk(data, bad={1})).run(progress_cb=seen.append)
        last = seen[-1]
        assert last.size == len(data)
        assert last.rescued + last.bad == len(data)
        assert last.percent == pytest.approx(100.0)

    def test_source_with_unknown_size_is_refused(self, tmp_path):
        disk = FakeDisk(b"")
        with pytest.raises(ImagingError):
            _imager(tmp_path, disk).run()
        assert disk.closed

    def test_invalid_block_size(self, tmp_path):
        with pytest.raises(ValueError):
            DiskImager("x", tmp_path / "a.img", block_size=1000, sector_size=512)

    def test_real_file_source(self, tmp_path):
        src = tmp_path / "source.bin"
        data = _pattern(100 * 1024)
        src.write_bytes(data)
        result = DiskImager(str(src), tmp_path / "copy.img", block_size=BLOCK).run()
        assert result.completed
        assert (tmp_path / "copy.img").read_bytes() == data


# ── Destination checks ───────────────────────────────────────────────────────


class TestCheckDestination:
    def test_ok(self, tmp_path):
        check_destination("\\\\.\\PhysicalDrive1", tmp_path / "a.img", 1024)

    def test_refuses_overwriting_the_source_file(self, tmp_path):
        src = tmp_path / "src.img"
        src.write_bytes(b"x" * 1024)
        with pytest.raises(ImagingError):
            check_destination(str(src), src, 1024)

    def test_refuses_directory(self, tmp_path):
        with pytest.raises(ImagingError):
            check_destination("src", tmp_path, 1024)

    def test_refuses_missing_parent(self, tmp_path):
        with pytest.raises(ImagingError):
            check_destination("src", tmp_path / "nope" / "a.img", 1024)

    def test_refuses_not_enough_space(self, tmp_path, monkeypatch):
        import shutil

        monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 10, 10))
        with pytest.raises(ImagingError, match="Espace insuffisant"):
            check_destination("src", tmp_path / "a.img", 1024)

    def test_refuses_volume_of_source_disk(self, tmp_path, monkeypatch):
        from app.core import imaging

        monkeypatch.setattr(imaging.Path, "drive", property(lambda self: "E:"), raising=False)
        with pytest.raises(ImagingError, match="disque source"):
            check_destination("\\\\.\\PhysicalDrive1", tmp_path / "a.img", 10,
                              source_letters=("E:",))


# ── Platform / detection helpers ─────────────────────────────────────────────


def test_device_size_regular_file(tmp_path):
    f = tmp_path / "f.bin"
    f.write_bytes(b"x" * 4321)
    assert device_size(str(f)) == 4321
    assert device_size(str(tmp_path / "missing")) == 0


def test_parse_windows_physical():
    payload = {
        "disks": [
            {"Index": 1, "Model": "Maxtor 2B020H1 USB Device", "Size": 20020250112,
             "InterfaceType": "USB", "MediaType": "External hard disk media",
             "BytesPerSector": 512},
            {"Index": 0, "Model": "Samsung SSD 980", "Size": 500107862016,
             "InterfaceType": "SCSI", "MediaType": "Fixed hard disk media"},
        ],
        "partitions": [{"DiskNumber": 0, "DriveLetter": "C"},
                       {"DiskNumber": 1, "DriveLetter": "E"}],
        "system": 0,
    }
    disks = parse_windows_physical(payload)
    assert [d["index"] for d in disks] == [0, 1]
    sys_disk, maxtor = disks
    assert sys_disk["is_system"] and sys_disk["letters"] == ["C:"]
    assert maxtor["device"] == "\\\\.\\PhysicalDrive1"
    assert maxtor["interface"] == "USB" and maxtor["letters"] == ["E:"]
    assert maxtor["kind"] == "physical" and not maxtor["is_system"]


def test_parse_windows_physical_single_disk_without_letters():
    payload = {"disks": {"Index": 2, "Model": "Maxtor", "Size": 20 * 10**9,
                         "InterfaceType": "USB"}, "partitions": None, "system": None}
    disks = parse_windows_physical(payload)
    assert len(disks) == 1 and disks[0]["letters"] == []


def test_list_linux_block_devices(tmp_path):
    sda = tmp_path / "sda"
    (sda / "device").mkdir(parents=True)
    (sda / "queue").mkdir()
    (sda / "size").write_text("39091248\n")
    (sda / "device" / "model").write_text("Maxtor 2B020H1\n")
    (sda / "removable").write_text("0\n")
    (sda / "queue" / "logical_block_size").write_text("512\n")
    loop = tmp_path / "loop0"
    loop.mkdir()
    (loop / "size").write_text("100\n")
    disks = list_linux_block_devices(tmp_path)
    assert len(disks) == 1
    assert disks[0]["device"] == "/dev/sda"
    assert disks[0]["size_bytes"] == 39091248 * 512
    assert disks[0]["model"] == "Maxtor 2B020H1"


def test_imaging_never_writes_to_source(tmp_path):
    src = tmp_path / "source.bin"
    data = _pattern(32 * 1024)
    src.write_bytes(data)
    before = os.stat(src).st_mtime_ns
    DiskImager(str(src), tmp_path / "copy.img", block_size=BLOCK).run()
    assert src.read_bytes() == data
    assert os.stat(src).st_mtime_ns == before
