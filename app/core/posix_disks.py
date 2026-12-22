"""
Volumes and disks on Linux and macOS.

* Linux: ``/sys/block`` and udev's database, which also list what is not
  mounted: a damaged file system, an old disk without a partition table.
* macOS: ``diskutil``. An APFS container is listed once, by the partition that
  holds it, because that is what the APFS reader needs.

``backing_devices()`` tells on which disks a folder is stored, so that
recovered files are never written over the disk they come from.
"""

from __future__ import annotations

import contextlib
import logging
import os
import plistlib
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is a runtime dependency
    psutil = None  # type: ignore[assignment]

_log = logging.getLogger("lumina.disks")

SYS_BLOCK = Path("/sys/block")
SYS_CLASS_BLOCK = Path("/sys/class/block")
UDEV_DATA = Path("/run/udev/data")

_DISKUTIL_TIMEOUT_S = 15.0
_MIN_UNKNOWN_BYTES = 16 * 1024 * 1024  # smaller and without a file system: boot code
_NOT_VOLUMES = {"swap", "LVM2_member", "crypto_LUKS", "linux_raid_member", "squashfs"}


def _entry(device: str, name: str, size: int, used: int, fs: str, mount: str, bus: str) -> dict:
    kind = fs or "Non reconnu"
    return {
        "device": device,
        "name": name,
        "size_gb": round(size / 1024**3, 1),
        "used_gb": round(used / 1024**3, 1),
        "size_bytes": size,
        "used_bytes": used,
        "fs": fs,
        "mountpoint": mount,
        "model": f"{kind}, non monté" if fs and not mount else kind,
        "interface": bus,
        "kind": "logical",
    }


def _used(mount: str) -> int:
    if mount and psutil is not None:
        with contextlib.suppress(OSError):
            return int(psutil.disk_usage(mount).used)
    return 0


# ── Linux ────────────────────────────────────────────────────────────────────


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _udev(node: Path, udev_data: Path) -> dict[str, str]:
    lines = _read(udev_data / f"b{_read(node / 'dev')}").splitlines()
    return dict(line[2:].split("=", 1) for line in lines if line.startswith("E:") and "=" in line)


def _label(raw: str) -> str:
    """udev writes unusual characters as ``\\x20``."""
    with contextlib.suppress(UnicodeError, ValueError):
        return raw.encode("latin-1").decode("unicode_escape").encode("latin-1").decode("utf-8")
    return raw


def linux_mounts() -> dict[str, tuple[str, str]]:
    """``{device: (mount point, file system)}``, the shortest mount point first."""
    mounts: dict[str, tuple[str, str]] = {}
    if psutil is None:
        return mounts
    for part in psutil.disk_partitions(all=False):
        device = os.path.realpath(part.device)
        if device not in mounts or len(part.mountpoint) < len(mounts[device][0]):
            mounts[device] = (part.mountpoint, part.fstype)
    return mounts


def list_linux_volumes(
    mounts: dict[str, tuple[str, str]],
    sys_block: Path = SYS_BLOCK,
    udev_data: Path = UDEV_DATA,
    used: Callable[[str], int] = _used,
) -> list[dict]:
    """Every partition that can be scanned, mounted or not."""
    volumes = []
    for disk in sorted(sys_block.iterdir()) if sys_block.is_dir() else ():
        if disk.name.startswith(("loop", "ram", "zram", "sr", "fd")):
            continue
        real = os.path.realpath(disk).lower()
        if _read(disk / "removable") == "1" or "/usb" in real:
            bus = "USB"
        elif disk.name.startswith("nvme"):
            bus = "NVMe"
        else:
            bus = "SSD" if _read(disk / "queue" / "rotational") == "0" else "SATA"
        parts = sorted(p for p in disk.iterdir() if (p / "partition").is_file())
        for node in parts or [disk]:
            size = int(_read(node / "size") or 0) * 512
            holders = node / "holders"
            if not size or (holders.is_dir() and any(holders.iterdir())):
                continue  # opened by LVM, LUKS or RAID: listed as that volume
            info = _udev(node, udev_data)
            device = f"/dev/{node.name}"
            mount, fs = mounts.get(device, ("", ""))
            fs = fs or info.get("ID_FS_TYPE", "")
            if fs in _NOT_VOLUMES or info.get("ID_PART_ENTRY_TYPE") in ("0x5", "0xf", "0x85"):
                continue
            if not fs and size < _MIN_UNKNOWN_BYTES:
                continue
            label = _label(info.get("ID_FS_LABEL_ENC", ""))
            if not label:
                label = "Système" if mount == "/" else os.path.basename(mount)
            what = "Volume" if node is disk else "Partition"
            title = f"{label} ({node.name})" if label else f"{what} {node.name}"
            volumes.append(_entry(device, title, size, used(mount), fs, mount, bus))
    return volumes


# ── macOS ────────────────────────────────────────────────────────────────────

# Volumes macOS keeps for itself in each start-up container.
_MACOS_VOLUMES = {"Preboot", "Recovery", "VM", "Update", "xART", "Hardware", "iSCPreboot"}
_MACOS_PARTITIONS = {"EFI", "Apple_partition_map", "Apple_Free", "Apple_Boot"}
_MACOS_FS = {
    "Apple_HFS": "HFS+",
    "Apple_HFSX": "HFS+",
    "Windows_FAT_32": "FAT32",
    "DOS_FAT_32": "FAT32",
    "Windows_FAT_16": "FAT16",
    "DOS_FAT_16": "FAT16",
    "Linux": "ext4",
    "Linux Filesystem": "ext4",
}


def diskutil(*args: str) -> dict[str, Any]:
    """Run ``diskutil <args> -plist``; an empty dict when it fails or hangs."""
    verb, rest = args[0], args[1:]
    try:
        done = subprocess.run(
            ["/usr/sbin/diskutil", verb, "-plist", *rest],
            capture_output=True,
            timeout=_DISKUTIL_TIMEOUT_S,
            check=False,
        )
        value = plistlib.loads(done.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired, plistlib.InvalidFileException) as exc:
        _log.warning("diskutil %s failed: %s", " ".join(args), exc)
        return {}
    return value if isinstance(value, dict) else {}


def _entries(listing: dict, key: str) -> list[dict]:
    value = listing.get(key)
    return [e for e in value if isinstance(e, dict)] if isinstance(value, list) else []


def _is_container(entry: dict) -> bool:
    return bool(_entries(entry, "APFSPhysicalStores"))


def _bus(disk: dict) -> str:
    return "USB" if _is_external(disk) else "SATA/NVMe"


def _is_external(info: dict) -> bool:
    return (
        info.get("Internal") is False
        or bool(info.get("RemovableMedia"))
        or info.get("BusProtocol") in ("USB", "Secure Digital", "FireWire")
    )


def _whole(identifier: str) -> str:
    """``disk0s2`` → ``disk0``."""
    return "disk" + identifier.removeprefix("disk").split("s", 1)[0]


def list_macos_volumes(
    listing: dict, info: Callable[[str], dict], used: Callable[[str], int] = _used
) -> list[dict]:
    volumes = []
    for entry in _entries(listing, "AllDisksAndPartitions"):
        if _is_container(entry):
            store = str(_entries(entry, "APFSPhysicalStores")[0].get("DeviceIdentifier") or "")
            disk = info(_whole(store))
            if not store or disk.get("BusProtocol") == "Disk Image":
                continue
            inside = _entries(entry, "APFSVolumes")
            shown = [v for v in inside if v.get("VolumeName") not in _MACOS_VOLUMES]
            names = [str(v["VolumeName"]) for v in shown if v.get("VolumeName")]
            mount = next((str(v["MountPoint"]) for v in shown if v.get("MountPoint")), "")
            taken = sum(int(v.get("CapacityInUse") or 0) for v in inside)
            title = f"{', '.join(names) or 'Conteneur APFS'} ({store})"
            size = int(entry.get("Size") or 0)
            volumes.append(
                _entry(f"/dev/{store}", title, size, taken, "APFS", mount, _bus(disk))
            )
            continue
        disk = info(str(entry.get("DeviceIdentifier") or ""))
        if disk.get("BusProtocol") == "Disk Image":
            continue
        for part in _entries(entry, "Partitions") or [entry]:
            content = str(part.get("Content") or "")
            name = str(part.get("DeviceIdentifier") or "")
            size = int(part.get("Size") or 0)
            if not name or not size or content in _MACOS_PARTITIONS or "APFS" in content:
                continue
            mount = str(part.get("MountPoint") or "")
            fs = _MACOS_FS.get(content, "")
            if content == "Microsoft Basic Data" or (mount and not fs):
                fs = str(info(name).get("FilesystemName") or fs)
            label = str(part.get("VolumeName") or "")
            title = f"{label} ({name})" if label else f"Partition {name}"
            volumes.append(
                _entry(f"/dev/{name}", title, size, used(mount), fs, mount, _bus(disk))
            )
    return volumes


def list_macos_disks(listing: dict, info: Callable[[str], dict]) -> list[dict]:
    entries = _entries(listing, "AllDisksAndPartitions")
    system = {
        _whole(str(store.get("DeviceIdentifier") or ""))
        for entry in entries
        if any(v.get("MountPoint") == "/" for v in _entries(entry, "APFSVolumes"))
        # The start-up volume is mounted from a snapshot, listed under it.
        or any(
            s.get("SnapshotMountPoint") == "/"
            for v in _entries(entry, "APFSVolumes")
            for s in _entries(v, "MountedSnapshots")
        )
        for store in _entries(entry, "APFSPhysicalStores")
    }
    disks: list[dict] = []
    for entry in entries:
        name = str(entry.get("DeviceIdentifier") or "")
        disk = info(name) if name else {}
        if not name or _is_container(entry) or disk.get("BusProtocol") == "Disk Image":
            continue
        size = int(entry.get("Size") or disk.get("TotalSize") or 0)
        model = str(disk.get("MediaName") or disk.get("IORegistryEntryName") or "").strip()
        mounts = [p.get("MountPoint") for p in [entry, *_entries(entry, "Partitions")]]
        disks.append(
            {
                "device": f"/dev/{name}",
                "name": f"Disque physique {name} — {model or 'inconnu'}",
                "size_gb": round(size / 1024**3, 1),
                "used_gb": 0.0,
                "size_bytes": size,
                "model": model or "Disque inconnu",
                "interface": "USB" if _is_external(disk) else "SATA/NVMe",
                "kind": "physical",
                "index": len(disks),
                "letters": [],
                "is_system": name in system or "/" in mounts,
                "bytes_per_sector": int(disk.get("DeviceBlockSize") or 512),
            }
        )
    return disks


def macos_info_cache() -> Callable[[str], dict]:
    """``diskutil info``, asked once per disk."""
    known: dict[str, dict] = {}

    def info(name: str) -> dict:
        if name not in known:
            known[name] = diskutil("info", name)
        return known[name]

    return info


# ── Where a folder is stored ─────────────────────────────────────────────────


def _mount_device(path: Path) -> str:
    """The device of the volume that holds *path*."""
    if psutil is None:
        return ""
    best, device = -1, ""
    for part in psutil.disk_partitions(all=True):
        mount = Path(part.mountpoint)
        depth = len(mount.parts)
        if depth >= best and (path == mount or mount in path.parents):
            best, device = depth, part.device
    return os.path.realpath(device) if device.startswith("/dev/") else ""


def _linux_backing(name: str, class_block: Path) -> set[str]:
    found: set[str] = set()
    todo = [name]
    while todo:
        name = todo.pop()
        node = class_block / name
        if name in found or not node.exists():
            continue
        found.add(name)
        if (node / "partition").is_file():
            todo.append(Path(os.path.realpath(node)).parent.name)
        if (node / "slaves").is_dir():
            todo.extend(p.name for p in (node / "slaves").iterdir())
    return found


def _macos_backing(name: str, listing: dict) -> set[str]:
    found = {name, _whole(name)}
    for entry in _entries(listing, "AllDisksAndPartitions"):
        if entry.get("DeviceIdentifier") in found:
            for store in _entries(entry, "APFSPhysicalStores"):
                part = str(store.get("DeviceIdentifier") or "")
                found |= {part, _whole(part)}
    return found


def backing_devices(path: str | Path, platform: str) -> set[str]:
    """
    Names of the partitions and disks under a folder: ``{"sda1", "sda"}``.
    Empty when unknown (network share, memory).
    """
    folder = Path(os.path.realpath(path))
    name = os.path.basename(_mount_device(folder))
    if not name:
        return set()
    if platform == "darwin":
        return _macos_backing(name, diskutil("list"))
    return _linux_backing(name, SYS_CLASS_BLOCK)


def device_name(device: str) -> str:
    """``/dev/rdisk2`` → ``disk2``, ``/dev/mapper/home`` → ``dm-0``."""
    name = os.path.basename(os.path.realpath(device))
    return name[1:] if name.startswith("rdisk") else name


def writes_on_source(source: str, folder: str | Path, platform: str) -> bool:
    """True when files saved in *folder* would land on the device *source*."""
    if platform == "win32" or not source.startswith("/dev/"):
        return False
    return device_name(source) in backing_devices(folder, platform)

