"""
Checks against the real disks of a Windows machine (the CI runner).

They exercise the code that only runs on Windows: drive letters through
ctypes, the two PowerShell queries and their fallbacks, raw reads from
``\\\\.\\PhysicalDriveN`` and a short image of the system disk. Everything is
read-only. Skipped elsewhere.
"""

from __future__ import annotations

import os
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

if sys.platform == "win32":
    from app.core import disk_detector as dd
    from app.core.fs_parser import read_partition_table
    from app.core.imaging import DiskImager, FileSource
    from app.core.platform import device_size, is_admin


def _system_letter() -> str:
    return (os.environ.get("SYSTEMDRIVE") or "C:")[:2].upper()


def test_volumes_answer_and_include_system_drive():
    disks = dd.DiskDetector.list_disks()
    by_dev = {d["device"]: d for d in disks}
    sys_vol = by_dev[_system_letter()]
    assert sys_vol["responding"] is True
    assert sys_vol["size_bytes"] > 0
    assert sys_vol["model"].startswith("Volume ")


def test_physical_disks_listed_with_system_disk():
    disks = dd.DiskDetector.list_physical_disks()
    assert disks, "no physical disk listed"
    system = [d for d in disks if d["is_system"]]
    assert len(system) == 1
    assert _system_letter() in system[0]["letters"]
    assert system[0]["size_bytes"] > 0


def test_letter_fallback_matches_get_partition():
    disks = dd.DiskDetector.list_physical_disks()
    system_index = next(d["index"] for d in disks if d["is_system"])
    fallback = dd._windows_partitions_fallback()
    assert fallback["system"] == system_index
    mapped = {p["DriveLetter"].upper(): p["DiskNumber"] for p in fallback["partitions"]}
    assert mapped[_system_letter()[0]] == system_index


@pytest.mark.skipif(sys.platform == "win32" and not is_admin(), reason="needs Administrator")
def test_physical_fallback_finds_same_disks():
    listed = {d["index"]: d for d in dd.DiskDetector.list_physical_disks()}
    probed = {d["Index"]: d for d in dd._windows_physical_fallback()}
    assert set(listed) <= set(probed)
    for index in listed:
        assert probed[index]["Size"] == device_size(f"\\\\.\\PhysicalDrive{index}")


@pytest.mark.skipif(sys.platform == "win32" and not is_admin(), reason="needs Administrator")
def test_image_start_of_system_disk(tmp_path):
    disks = dd.DiskDetector.list_physical_disks()
    system = next(d for d in disks if d["is_system"])
    path = system["device"]
    size = device_size(path)
    assert size > 64 * 1024 * 1024

    # Raw reads at the start and in the last MiB (sector-aligned, as Windows needs).
    src = FileSource(path)
    try:
        assert src.size == size
        head = src.read_at(0, 512)
        assert head[510:512] == b"\x55\xAA"
        tail = src.read_at(size - 1024 * 1024, 1024 * 1024)
        assert len(tail) == 1024 * 1024
    finally:
        src.close()

    # A real imaging run through the timed reader, limited to 8 MiB.
    image = tmp_path / "system_head.img"
    limited = FileSource(path, size=8 * 1024 * 1024)
    try:
        result = DiskImager(path, image, reader=limited, resume=False).run()
    finally:
        limited.close()
    assert result.completed
    assert result.bad == 0
    assert image.stat().st_size == 8 * 1024 * 1024
    with open(image, "rb") as fh:
        assert fh.read(512)[510:512] == b"\x55\xAA"
    fd = os.open(str(image), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        assert read_partition_table(fd), "partition table not found in the image"
    finally:
        os.close(fd)
