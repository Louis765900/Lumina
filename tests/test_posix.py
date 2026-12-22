"""Linux and macOS: disks, volumes, destination guard, administrator rights."""

from __future__ import annotations

import os
import stat
import struct
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app.core import platform as plat
from app.core import posix_disks as pd

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux and macOS only")

GB = 1024**3


# ── Linux volumes ────────────────────────────────────────────────────────────


class Sys:
    """A small /sys/block with udev's database."""

    def __init__(self, root: Path) -> None:
        self.block = root / "block"
        self.udev = root / "udev"
        self.udev.mkdir(parents=True)
        self.block.mkdir()
        self.minor = 0

    def node(self, path: str, size: int, *, part: bool = False, **udev: str) -> Path:
        node = self.block / path
        node.mkdir(parents=True)
        self.minor += 1
        (node / "dev").write_text(f"8:{self.minor}\n")
        (node / "size").write_text(f"{size // 512}\n")
        (node / "holders").mkdir()
        if part:
            (node / "partition").write_text("1\n")
        lines = "".join(f"E:{k}={v}\n" for k, v in udev.items())
        (self.udev / f"b8:{self.minor}").write_text("S:x\nI:12\n" + lines)
        return node

    def volumes(self, mounts=None) -> dict[str, dict]:
        found = pd.list_linux_volumes(mounts or {}, self.block, self.udev, lambda _m: 5 * GB)
        return {v["device"]: v for v in found}


def test_linux_lists_mounted_and_unmounted_volumes(tmp_path):
    fake = Sys(tmp_path)
    fake.node("sda", 100 * GB)
    fake.node("sda/sda1", 90 * GB, part=True, ID_FS_TYPE="ext4")
    fake.node("sda/sda2", GB, part=True, ID_FS_TYPE="swap")
    fake.node("sda/sda3", 1024, part=True, ID_PART_ENTRY_TYPE="0x5")
    label = "Photos\\x20\\xc3\\xa9t\\xc3\\xa9"
    fake.node("sdb", 32 * GB)
    fake.node("sdb/sdb1", 32 * GB, part=True, ID_FS_TYPE="vfat", ID_FS_LABEL_ENC=label)
    (fake.block / "sdb" / "removable").write_text("1\n")
    fake.node("sdc", 40 * GB)  # an old disk without a readable partition table
    fake.node("loop0", GB, ID_FS_TYPE="squashfs")
    volumes = fake.volumes({"/dev/sda1": ("/", "ext4")})
    assert list(volumes) == ["/dev/sda1", "/dev/sdb1", "/dev/sdc"]
    system = volumes["/dev/sda1"]
    assert system["name"] == "Système (sda1)"
    assert (system["mountpoint"], system["used_gb"]) == ("/", 5.0)
    usb = volumes["/dev/sdb1"]
    assert usb["name"] == "Photos été (sdb1)"
    assert (usb["interface"], usb["fs"], usb["size_gb"]) == ("USB", "vfat", 32.0)
    assert volumes["/dev/sdc"]["model"] == "Non reconnu, non monté"


def test_linux_shows_an_unlocked_volume_once(tmp_path):
    fake = Sys(tmp_path)
    fake.node("nvme0n1", 100 * GB)
    locked = fake.node("nvme0n1/nvme0n1p1", 99 * GB, part=True, ID_FS_TYPE="crypto_LUKS")
    (locked / "holders" / "dm-0").mkdir()
    fake.node("dm-0", 99 * GB, ID_FS_TYPE="ext4")
    assert list(fake.volumes()) == ["/dev/dm-0"]


# ── macOS, from what diskutil prints ─────────────────────────────────────────

LISTING = {
    "AllDisksAndPartitions": [
        {
            "DeviceIdentifier": "disk0",
            "Content": "GUID_partition_scheme",
            "Size": 500 * GB,
            "Partitions": [
                {"DeviceIdentifier": "disk0s1", "Content": "EFI", "Size": GB // 5},
                {"DeviceIdentifier": "disk0s2", "Content": "Apple_APFS", "Size": 499 * GB},
            ],
        },
        {
            "DeviceIdentifier": "disk3",
            "Content": "EF57347C-0000-11AA-AA11-00306543ECAC",
            "Size": 499 * GB,
            "APFSPhysicalStores": [{"DeviceIdentifier": "disk0s2"}],
            "APFSVolumes": [
                {
                    "DeviceIdentifier": "disk3s1",
                    "VolumeName": "Macintosh HD",
                    "CapacityInUse": 10 * GB,
                    "MountedSnapshots": [{"SnapshotMountPoint": "/"}],
                },
                {"DeviceIdentifier": "disk3s2", "VolumeName": "Preboot", "CapacityInUse": GB},
                {
                    "DeviceIdentifier": "disk3s5",
                    "VolumeName": "Data",
                    "MountPoint": "/System/Volumes/Data",
                    "CapacityInUse": 200 * GB,
                },
            ],
        },
        {
            "DeviceIdentifier": "disk4",
            "Content": "FDisk_partition_scheme",
            "Size": 32 * GB,
            "Partitions": [
                {
                    "DeviceIdentifier": "disk4s1",
                    "Content": "Windows_FAT_32",
                    "Size": 32 * GB,
                    "VolumeName": "CARTE",
                    "MountPoint": "/Volumes/CARTE",
                },
                {"DeviceIdentifier": "disk4s2", "Content": "Linux", "Size": GB},
            ],
        },
        {"DeviceIdentifier": "disk5", "Content": "", "Size": 40 * GB},
        {
            "DeviceIdentifier": "disk6",
            "Size": GB,
            "Partitions": [{"DeviceIdentifier": "disk6s1", "Content": "Apple_HFS", "Size": GB}],
        },
    ]
}
INFO = {
    "disk0": {"Internal": True, "MediaName": "APPLE SSD", "DeviceBlockSize": 4096},
    "disk4": {"Internal": False, "BusProtocol": "USB", "MediaName": "Card Reader"},
    "disk5": {"Internal": False, "BusProtocol": "USB", "MediaName": "Maxtor"},
    "disk6": {"BusProtocol": "Disk Image"},
}


def test_macos_volumes():
    found = pd.list_macos_volumes(LISTING, lambda n: INFO.get(n, {}), lambda _m: GB)
    volumes = {v["device"]: v for v in found}
    assert list(volumes) == ["/dev/disk0s2", "/dev/disk4s1", "/dev/disk4s2", "/dev/disk5"]
    main = volumes["/dev/disk0s2"]  # the partition, that the APFS reader understands
    assert main["name"] == "Macintosh HD, Data (disk0s2)"
    assert (main["fs"], main["used_gb"], main["interface"]) == ("APFS", 211.0, "SATA/NVMe")
    card = volumes["/dev/disk4s1"]
    assert (card["name"], card["fs"], card["interface"]) == ("CARTE (disk4s1)", "FAT32", "USB")
    assert volumes["/dev/disk4s2"]["name"] == "Partition disk4s2"


def test_macos_disks():
    disks = pd.list_macos_disks(LISTING, lambda n: INFO.get(n, {}))
    assert [d["device"] for d in disks] == ["/dev/disk0", "/dev/disk4", "/dev/disk5"]
    assert [d["is_system"] for d in disks] == [True, False, False]
    assert disks[0]["bytes_per_sector"] == 4096
    assert disks[2]["name"] == "Disque physique disk5 — Maxtor"


@pytest.mark.parametrize("listing", [{}, {"AllDisksAndPartitions": None}])
def test_macos_without_an_answer(listing):
    assert pd.list_macos_volumes(listing, lambda _n: {}) == []
    assert pd.list_macos_disks(listing, lambda _n: {}) == []


def test_diskutil_that_hangs_or_fails(monkeypatch):
    def hang(*_a, **kw):
        raise subprocess.TimeoutExpired("diskutil", kw["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    assert pd.diskutil("list") == {}
    done = subprocess.CompletedProcess([], 1, b"not a plist", b"")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: done)
    assert pd.diskutil("info", "disk9") == {}


def test_macos_disk_size(monkeypatch, tmp_path):
    fcntl = pytest.importorskip("fcntl")
    device = tmp_path / "rdisk"
    device.touch()
    answers = {0x40046418: struct.pack("=I", 4096), 0x40086419: struct.pack("=Q", 1000)}
    monkeypatch.setattr(fcntl, "ioctl", lambda _fd, request, _buf: answers[request])
    assert plat._mac_ioctl_length(str(device)) == 4096 * 1000
    assert plat._mac_ioctl_length(str(tmp_path / "missing")) == 0


# ── Never write on the source disk ───────────────────────────────────────────


@pytest.fixture
def stored_on(monkeypatch, tmp_path):
    """/home/moi is on sda2, through an encrypted volume."""
    sysfs = tmp_path / "sys"
    (sysfs / "devices" / "sda" / "sda1").mkdir(parents=True)
    (sysfs / "devices" / "sda" / "sda2").mkdir()
    (sysfs / "devices" / "dm-0" / "slaves" / "sda2").mkdir(parents=True)
    classes = sysfs / "class"
    classes.mkdir()
    for name in ("sda", "sda/sda1", "sda/sda2", "dm-0"):
        node = sysfs / "devices" / name
        if "/" in name:
            (node / "partition").touch()
        (classes / node.name).symlink_to(node)
    monkeypatch.setattr(pd, "SYS_CLASS_BLOCK", classes)
    monkeypatch.setattr(pd, "_mount_device", lambda _p: "/dev/dm-0")


@pytest.mark.parametrize(
    ("source", "blocked"),
    [
        ("/dev/dm-0", True),
        ("/dev/sda2", True),
        ("/dev/sda", True),
        ("/dev/sda1", False),
        ("/dev/sdb", False),
        ("/home/moi/disque.img", False),
    ],
)
def test_destination_on_the_source_disk(stored_on, tmp_path, source, blocked):
    assert pd.writes_on_source(source, tmp_path, "linux") is blocked


def test_destination_on_the_source_disk_macos(monkeypatch, tmp_path):
    monkeypatch.setattr(pd, "_mount_device", lambda _p: "/dev/disk3s5")
    monkeypatch.setattr(pd, "diskutil", lambda *_a: LISTING)
    for source, blocked in (
        ("/dev/disk0s2", True),
        ("/dev/rdisk0", True),
        ("/dev/disk3", True),
        ("/dev/disk4s1", False),
    ):
        assert pd.writes_on_source(source, tmp_path, "darwin") is blocked, source


def test_recovery_and_imaging_refuse_the_source_disk(stored_on, monkeypatch, tmp_path):
    from app.core import imaging, recovery

    for module in (imaging, recovery):
        monkeypatch.setattr(module, "PLATFORM", "linux")
    check = recovery.validate_recovery_destination([{"device": "/dev/sda"}], tmp_path / "out")
    assert check.blocked is True
    assert not (tmp_path / "out").exists()  # not even a folder on that disk
    ok = recovery.validate_recovery_destination([{"device": "/dev/sdb"}], tmp_path / "out")
    assert (ok.blocked, ok.warning) == (False, False)
    assert (tmp_path / "out").is_dir()
    with pytest.raises(imaging.ImagingError, match="disque source"):
        imaging.check_destination("/dev/sda", tmp_path / "a.img", 10)
    imaging.check_destination("/dev/sdb", tmp_path / "a.img", 10)


def test_mount_device_takes_the_deepest_mount(monkeypatch, tmp_path):
    from types import SimpleNamespace as Part

    inside = tmp_path / "usb"
    mounts = [
        Part(mountpoint="/", device="/dev/sda1"),
        Part(mountpoint=str(inside), device="/dev/sdb1"),
        Part(mountpoint=str(tmp_path / "net"), device="nas:/x"),
    ]
    monkeypatch.setattr(pd.psutil, "disk_partitions", lambda all: mounts)
    assert pd._mount_device(inside / "a" / "b") == "/dev/sdb1"
    assert pd._mount_device(tmp_path / "usb2") == "/dev/sda1"
    assert pd._mount_device(tmp_path / "net" / "a") == ""


# ── Administrator rights ─────────────────────────────────────────────────────


@pytest.fixture
def session(monkeypatch, tmp_path):
    for name in (*plat._SESSION_VARS, "APPIMAGE", "LUMINA_UID", "PKEXEC_UID", "SUDO_UID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DISPLAY", ":7")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("LUMINA_SECRET", "x")
    (tmp_path / ".Xauthority").touch()
    return tmp_path


def _fake_pkexec(folder: Path, body: str, monkeypatch) -> None:
    tool = folder / "bin" / "pkexec"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\n" + body)
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc")
def test_linux_relaunch_with_pkexec(session, monkeypatch):
    script = session / "l'appli.py"
    script.write_text(
        textwrap.dedent("""
            import json, os, sys, time
            with open(os.path.dirname(os.path.abspath(__file__)) + "/seen.tmp", "w") as f:
                json.dump([sys.argv[1:], sorted(os.environ)], f)
            os.replace(f.name, f.name[:-4] + ".json")
            time.sleep(1)
        """)
    )
    # Like the real one: asks, then becomes the program with a clean environment.
    _fake_pkexec(session, 'sleep 0.3; exec env -i "$@"\n', monkeypatch)
    monkeypatch.setattr(plat, "PLATFORM", "linux")
    assert plat.request_elevation([str(script), "--x"]) is True
    import json
    import time

    for _ in range(100):
        if (session / "seen.json").exists():
            break
        time.sleep(0.05)
    argv, env = json.loads((session / "seen.json").read_text())
    assert argv[:2] == ["--x", "--elevated"]
    assert "DISPLAY=:7" in argv
    assert f"XAUTHORITY={session}/.Xauthority" in argv
    assert "WAYLAND_DISPLAY=/run/user/1000/wayland-0" in argv
    assert f"LUMINA_UID={os.getuid()}" in argv
    assert not any("SECRET" in item for item in [*argv, *env])


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc")
def test_linux_password_refused(session, monkeypatch):
    _fake_pkexec(session, "exit 126\n", monkeypatch)
    monkeypatch.setattr(plat, "PLATFORM", "linux")
    assert plat.request_elevation(["main.py"]) is False
    monkeypatch.setenv("PATH", "/nowhere")
    assert plat.request_elevation(["main.py"]) is False


def test_appimage_starts_itself_again(session, monkeypatch):
    monkeypatch.setenv("APPIMAGE", "/home/moi/Lumina.AppImage")
    assert plat._own_command(["/tmp/.mount/x", "a"]) == ["/home/moi/Lumina.AppImage", "a"]


def test_macos_relaunch_quotes_the_command(session, monkeypatch):
    seen = {}

    def run(cmd, **_kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(plat, "PLATFORM", "darwin")
    monkeypatch.setattr(plat, "_own_command", lambda _a: ['/App "x"\\y/Lumina'])
    assert plat.request_elevation(["x"]) is True
    script = seen["cmd"][2]
    assert script.startswith("do shell script \"'/App \\\"x\\\"\\\\y/Lumina' --elevated ")
    assert script.endswith("with administrator privileges")


def test_session_is_taken_over(session, monkeypatch):
    monkeypatch.setattr(plat, "_real_user", lambda: (1000, 1000, "/home/moi"))
    argv = ["lumina", "x", "--elevated", "DISPLAY=:9", "LD_PRELOAD=/evil", "LUMINA_UID=1000"]
    assert plat.adopt_user_session(argv) == ["lumina", "x"]
    assert os.environ["DISPLAY"] == ":9"
    assert os.environ["HOME"] == "/home/moi"
    assert "LD_PRELOAD" not in os.environ
    assert plat.adopt_user_session(["lumina"]) == ["lumina"]


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() != 0, reason="needs root")
def test_files_belong_to_the_user(session, monkeypatch, tmp_path):
    import pwd

    user = next(u for u in pwd.getpwall() if u.pw_uid not in (0,))
    monkeypatch.setenv("LUMINA_UID", str(user.pw_uid))
    plat.make_dirs(tmp_path / "a" / "b")
    (tmp_path / "a" / "b" / "f").touch()
    plat.give_folder_to_user(tmp_path / "a")
    for name in ("a", "a/b", "a/b/f"):
        assert (tmp_path / name).stat().st_uid == user.pw_uid
    assert tmp_path.stat().st_uid == 0
    assert stat.S_ISDIR((tmp_path / "a" / "b").stat().st_mode)
