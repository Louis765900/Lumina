"""Disk listing must not freeze on a disk that does not answer (old, dying disks)."""

from __future__ import annotations

import threading
import time

import pytest

from app.core import disk_detector as dd


@pytest.fixture(autouse=True)
def _fast_timeouts(monkeypatch):
    monkeypatch.setattr(dd, "_VOLUME_TIMEOUT_S", 0.2)
    dd._stuck.clear()
    yield
    dd._stuck.clear()


def test_call_with_timeout_returns_value():
    assert dd.call_with_timeout("ok", lambda: 42, 1.0) == (True, 42)


def test_call_with_timeout_propagates_errors():
    def boom():
        raise OSError("not ready")

    with pytest.raises(OSError):
        dd.call_with_timeout("err", boom, 1.0)


def test_stuck_call_is_not_started_twice():
    release = threading.Event()
    calls = []

    def hang():
        calls.append(1)
        release.wait(5)
        return "late"

    t0 = time.monotonic()
    assert dd.call_with_timeout("hang", hang, 0.1) == (False, None)
    # While the first probe is blocked, a refresh answers at once and does not
    # pile up another blocked thread.
    assert dd.call_with_timeout("hang", hang, 0.1) == (False, None)
    assert time.monotonic() - t0 < 1.0
    assert len(calls) == 1

    release.set()
    dd._stuck["hang"].join(2)
    assert dd.call_with_timeout("hang", lambda: "again", 1.0) == (True, "again")


def test_volume_entries_lists_hung_volume_without_blocking():
    release = threading.Event()

    def probe(root):
        if root.startswith("K"):
            release.wait(5)  # the Maxtor: Windows waits on it
        if root.startswith("E"):
            raise OSError(21, "device not ready")  # empty card reader
        return ("NTFS", 500 * 1024 ** 3, 200 * 1024 ** 3)

    roots = [("C:\\", 3), ("E:\\", 2), ("K:\\", 3), ("Z:\\", 4)]
    t0 = time.monotonic()
    try:
        disks = dd.volume_entries(roots, probe)
    finally:
        release.set()
    assert time.monotonic() - t0 < 2.0

    by_dev = {d["device"]: d for d in disks}
    assert set(by_dev) == {"C:", "K:"}  # E: not ready, Z: network drive
    assert by_dev["C:"]["responding"] is True
    assert by_dev["C:"]["size_gb"] == 500.0
    assert by_dev["C:"]["model"] == "Volume NTFS"
    assert by_dev["K:"]["responding"] is False
    assert "ne répond pas" in by_dev["K:"]["name"]
    assert by_dev["K:"]["size_bytes"] == 0


def test_removable_volume_is_usb():
    disks = dd.volume_entries([("F:\\", 2)], lambda r: ("FAT32", 8 * 1024 ** 3, 0))
    assert disks[0]["interface"] == "USB"


def test_unmapped_letters_mark_letterless_disks_unknown():
    payload = {
        "disks": [
            {"Index": 0, "Model": "NVME SAMSUNG", "Size": 1000 * 1024 ** 3},
            {"Index": 7, "Model": "Maxtor 2B020H1", "Size": 20_496_236_544,
             "InterfaceType": "USB"},
        ],
        "partitions": [{"DiskNumber": 0, "DriveLetter": "C"}],
        "system": 0,
        "unmapped": ["K:"],
    }
    disks = {d["index"]: d for d in dd.parse_windows_physical(payload)}
    assert disks[0]["letters"] == ["C:"]
    assert disks[0]["letters_known"] is True
    assert disks[0]["is_system"] is True
    assert disks[7]["letters"] == []
    assert disks[7]["letters_known"] is False
    assert disks[7]["interface"] == "USB"
    assert disks[7]["size_gb"] == 19.1


def test_all_letters_mapped_means_known():
    payload = {"disks": [{"Index": 1, "Model": "X", "Size": 1}], "partitions": [], "system": None}
    assert dd.parse_windows_physical(payload)[0]["letters_known"] is True


def test_partitions_screen_never_queries_disks_on_ui_thread(qapp, monkeypatch):
    """A disk that never answers must not freeze Lumina's start-up."""
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtTest import QTest

    from app.ui import screen_partitions

    release = threading.Event()
    ui_thread = threading.get_ident()
    calls = []

    def slow_list():
        calls.append(threading.get_ident())
        release.wait(5)
        return [{"device": "C:", "size_bytes": 100, "used_bytes": 40, "fs": "NTFS",
                 "kind": "logical", "responding": True},
                {"device": "K:", "size_bytes": 0, "used_bytes": 0, "fs": "",
                 "kind": "logical", "responding": False}]

    monkeypatch.setattr(dd.DiskDetector, "list_disks", staticmethod(slow_list))
    screen = None
    try:
        t0 = time.monotonic()
        screen = screen_partitions.PartitionsScreen()
        # The constructor returns while the disk query is still blocked.
        assert time.monotonic() - t0 < 4.0
        assert ui_thread not in calls
    finally:
        release.set()
    for _ in range(100):
        QTest.qWait(50)
        if screen.findChildren(screen_partitions._PartRow):
            break
    rows = screen.findChildren(screen_partitions._PartRow)
    assert len(rows) == 2
    assert calls and ui_thread not in calls
    # Let the worker thread end before the screen goes away.
    for _ in range(100):
        if screen._disk_worker is None:
            break
        QTest.qWait(50)
    QTest.qWait(100)
    screen.deleteLater()
