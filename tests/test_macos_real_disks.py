"""
Checks against the real disks of a Mac (the CI runner). Read-only.

They exercise what the other tests can only imitate: diskutil's answers, the
size of a raw disk, unaligned reads, and the APFS volume macOS runs from.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")

if sys.platform == "darwin":
    from app.core import posix_disks as pd
    from app.core.disk_detector import DiskDetector
    from app.core.fs_parser import read_aligned
    from app.core.platform import device_size, is_admin, to_raw_device

    needs_root = pytest.mark.skipif(not is_admin(), reason="needs administrator rights")
else:
    needs_root = pytest.mark.skip(reason="macOS only")


def test_volumes_and_disks_are_listed():
    volumes = DiskDetector.list_disks()
    assert any(v["fs"] == "APFS" and v["size_bytes"] > 0 for v in volumes), volumes
    disks = DiskDetector.list_physical_disks()
    assert any(d["is_system"] for d in disks), disks


def test_system_disk_is_refused_as_destination():
    system = next(d for d in DiskDetector.list_physical_disks() if d["is_system"])
    assert pd.writes_on_source(system["device"], Path.home(), "darwin") is True


@needs_root
def test_raw_disk_can_be_read():
    system = next(d for d in DiskDetector.list_physical_disks() if d["is_system"])
    device = to_raw_device(system["device"])
    assert device.startswith("/dev/rdisk")
    try:
        fd = os.open(device, os.O_RDONLY)
    except PermissionError:
        pytest.skip("macOS protects this disk (Full Disk Access)")
    try:
        assert device_size(device) == system["size_bytes"]
        assert read_aligned(fd, 512, 8) == b"EFI PART" or read_aligned(fd, 4096, 8) == b"EFI PART"
    finally:
        os.close(fd)
