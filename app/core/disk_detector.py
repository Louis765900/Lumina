"""
Lumina - Disk Detector

* ``list_disks()``          — logical volumes (drive letters / mount points) via psutil.
* ``list_physical_disks()`` — whole physical disks (``\\\\.\\PhysicalDriveN`` on
  Windows, ``/dev/sdX`` on Linux). These are needed when a damaged or very old
  disk gets no drive letter, and as the source of a full disk image.

Both return an empty list when nothing is accessible (e.g. CI environments).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is a runtime dependency
    psutil = None  # type: ignore[assignment]

_log = logging.getLogger("lumina.disks")

# One PowerShell call returns disks, their drive letters and the system disk.
_PS_PHYSICAL = r"""
$ErrorActionPreference = 'SilentlyContinue'
$disks = @(Get-CimInstance Win32_DiskDrive | Select-Object Index,Model,Size,InterfaceType,MediaType,SerialNumber,BytesPerSector)
$parts = @()
try {
  $parts = @(Get-Partition -ErrorAction Stop | Where-Object { $_.DriveLetter } |
    Select-Object DiskNumber, @{n='DriveLetter'; e={[string]$_.DriveLetter}})
} catch {}
$sys = $null
try { $sys = (Get-Partition -DriveLetter $env:SystemDrive.Substring(0,1) -ErrorAction Stop).DiskNumber } catch {}
[pscustomobject]@{ disks = $disks; partitions = $parts; system = $sys } | ConvertTo-Json -Depth 4 -Compress
"""


def _as_list(value: object) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _gb(n: int) -> float:
    return round(n / (1024 ** 3), 1)


def parse_windows_physical(payload: dict) -> list[dict]:
    """Turn the PowerShell JSON payload into Lumina disk dicts."""
    letters: dict[int, list[str]] = {}
    for part in _as_list(payload.get("partitions")):
        try:
            num = int(part.get("DiskNumber"))
        except (TypeError, ValueError):
            continue
        letter = str(part.get("DriveLetter") or "").strip()
        if letter and letter[0].isalpha():
            letters.setdefault(num, []).append(f"{letter[0].upper()}:")

    system = payload.get("system")
    try:
        system_index = int(system) if system is not None else None
    except (TypeError, ValueError):
        system_index = None

    disks: list[dict] = []
    for d in _as_list(payload.get("disks")):
        try:
            index = int(d.get("Index"))
        except (TypeError, ValueError):
            continue
        size = int(d.get("Size") or 0)
        model = str(d.get("Model") or "Disque inconnu").strip()
        iface = str(d.get("InterfaceType") or "").strip().upper()
        media = str(d.get("MediaType") or "")
        is_usb = iface == "USB" or "external" in media.lower() or "removable" in media.lower()
        disk_letters = sorted(letters.get(index, []))
        disks.append({
            "device": f"\\\\.\\PhysicalDrive{index}",
            "name": f"Disque physique {index} — {model}",
            "size_gb": _gb(size),
            "used_gb": 0.0,
            "size_bytes": size,
            "model": model,
            "interface": "USB" if is_usb else (iface or "SATA/NVMe"),
            "kind": "physical",
            "index": index,
            "letters": disk_letters,
            "is_system": system_index == index,
            "bytes_per_sector": int(d.get("BytesPerSector") or 512),
        })
    disks.sort(key=lambda x: x["index"])
    return disks


def list_linux_block_devices(sys_block: str | Path = "/sys/block") -> list[dict]:
    """Physical block devices from sysfs (loop/ram/zram/device-mapper skipped)."""
    root = Path(sys_block)
    if not root.is_dir():
        return []
    disks: list[dict] = []
    for entry in sorted(root.iterdir()):
        name = entry.name
        if name.startswith(("loop", "ram", "zram", "dm-", "sr", "fd", "md")):
            continue
        try:
            sectors = int((entry / "size").read_text().strip() or 0)
        except (OSError, ValueError):
            continue
        if sectors <= 0:
            continue
        size = sectors * 512  # sysfs always counts 512-byte units
        model = ""
        for rel in ("device/model", "device/name"):
            try:
                model = (entry / rel).read_text().strip()
                if model:
                    break
            except OSError:
                continue
        removable = False
        with contextlib.suppress(OSError):
            removable = (entry / "removable").read_text().strip() == "1"
        is_usb = removable or "usb" in os.path.realpath(entry).lower()
        try:
            bps = int((entry / "queue" / "logical_block_size").read_text().strip())
        except (OSError, ValueError):
            bps = 512
        disks.append({
            "device": f"/dev/{name}",
            "name": f"Disque physique {name} — {model or 'inconnu'}",
            "size_gb": _gb(size),
            "used_gb": 0.0,
            "size_bytes": size,
            "model": model or "Disque inconnu",
            "interface": "USB" if is_usb else "SATA/NVMe",
            "kind": "physical",
            "index": len(disks),
            "letters": [],
            "is_system": False,
            "bytes_per_sector": bps,
        })
    return disks


class DiskDetector:
    @staticmethod
    def list_disks() -> list[dict]:
        """Returns the logical volumes detected on the system."""
        if psutil is None:
            return []

        disks = []
        seen_devices = set()

        try:
            for part in psutil.disk_partitions(all=False):
                device = part.device.rstrip("\\")
                if device in seen_devices:
                    continue
                seen_devices.add(device)

                try:
                    usage = psutil.disk_usage(part.mountpoint)
                    size_bytes = usage.total
                    used_bytes = usage.used
                except Exception:
                    size_bytes = 0
                    used_bytes = 0

                size_gb = round(size_bytes / (1024 ** 3), 1)
                used_gb = round(used_bytes / (1024 ** 3), 1)

                # Try to guess if removable via options
                is_usb = "removable" in part.opts.lower()

                disks.append({
                    "device": device,
                    "name": f"Disque Local ({device})",
                    "size_gb": size_gb,
                    "used_gb": used_gb,
                    "size_bytes": size_bytes,
                    "model": f"Volume {part.fstype}",
                    "interface": "USB" if is_usb else "SATA/NVMe",
                    "kind": "logical",
                })
        except Exception:
            pass

        return disks

    @staticmethod
    def list_physical_disks() -> list[dict]:
        """
        Returns whole physical disks. On Windows this lists every
        ``\\\\.\\PhysicalDriveN`` even when Windows gave it no drive letter
        (unreadable partition table, unknown filesystem, …).
        """
        if sys.platform == "win32":
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_PHYSICAL],
                    capture_output=True, text=True, timeout=25,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                out = proc.stdout.strip()
                if not out:
                    return []
                return parse_windows_physical(json.loads(out))
            except Exception as exc:
                _log.warning("Physical disk listing failed: %s", exc)
                return []
        if sys.platform.startswith("linux"):
            return list_linux_block_devices()
        return []
