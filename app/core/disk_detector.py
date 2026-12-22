"""
Lumina - Disk Detector

* ``list_disks()``          — logical volumes (drive letters / mount points) via psutil.
* ``list_physical_disks()`` — whole physical disks (``\\\\.\\PhysicalDriveN`` on
  Windows, ``/dev/sdX`` on Linux, ``/dev/diskN`` on macOS). These are needed when a damaged or very old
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
import threading
from pathlib import Path

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is a runtime dependency
    psutil = None  # type: ignore[assignment]

from app.core import posix_disks

_log = logging.getLogger("lumina.disks")

# Two separate PowerShell calls. Get-Partition goes through the Storage
# Management service, the one "Gestion des disques" waits on: a dying or slow
# disk can block it for minutes. Win32_DiskDrive answers from the disk class
# driver. Running them apart keeps the disk list when the partition query hangs.
_PS_DISKS = r"""
$ErrorActionPreference = 'SilentlyContinue'
@(Get-CimInstance Win32_DiskDrive | Select-Object Index,Model,Size,InterfaceType,MediaType,SerialNumber,BytesPerSector) | ConvertTo-Json -Depth 3 -Compress
"""

_PS_PARTITIONS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$parts = @()
try {
  $parts = @(Get-Partition -ErrorAction Stop | Where-Object { $_.DriveLetter } |
    Select-Object DiskNumber, @{n='DriveLetter'; e={[string]$_.DriveLetter}})
} catch {}
$sys = $null
try { $sys = (Get-Partition -DriveLetter $env:SystemDrive.Substring(0,1) -ErrorAction Stop).DiskNumber } catch {}
[pscustomobject]@{ partitions = $parts; system = $sys } | ConvertTo-Json -Depth 4 -Compress
"""

_DISKS_TIMEOUT_S = 20.0
_PARTITIONS_TIMEOUT_S = 10.0
_VOLUME_TIMEOUT_S = 4.0
_MAX_PHYSICAL_PROBE = 16

# Probes still blocked inside Windows, by key. A thread stuck in a kernel call
# cannot be cancelled; while it is alive the same device is not probed again
# (the Home and SD screens refresh every few seconds).
_stuck: dict[str, threading.Thread] = {}
_stuck_lock = threading.Lock()


def call_with_timeout(key: str, fn, timeout: float):
    """
    Run ``fn()`` in a daemon thread and wait at most ``timeout`` seconds.

    Returns ``(True, value)`` when it finished, ``(False, None)`` when it is
    still running (or a previous call for ``key`` still is). Exceptions raised
    by ``fn`` propagate.
    """
    with _stuck_lock:
        previous = _stuck.get(key)
        if previous is not None:
            if previous.is_alive():
                return False, None
            del _stuck[key]

    box: dict = {}

    def runner() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # re-raised in the caller
            box["error"] = exc

    thread = threading.Thread(target=runner, name=f"lumina-probe-{key}", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        with _stuck_lock:
            _stuck[key] = thread
        _log.warning("%s did not answer within %.0f s", key, timeout)
        return False, None
    if "error" in box:
        raise box["error"]
    return True, box.get("value")


def _run_powershell(script: str) -> subprocess.Popen:  # pragma: no cover - Windows only
    return subprocess.Popen(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _collect_json(proc: subprocess.Popen, timeout: float):
    """Wait for a PowerShell process; JSON output, or None on timeout/error."""
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        with contextlib.suppress(Exception):
            proc.communicate(timeout=5)
        return None
    except Exception:
        return None
    out = (out or "").strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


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

    # Letters that could not be tied to a disk: a disk without letters may own them.
    unmapped = list(payload.get("unmapped") or [])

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
            "letters_known": bool(disk_letters) or not unmapped,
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


# ── Windows volume probing ───────────────────────────────────────────────────

_DRIVE_REMOVABLE = 2
_DRIVE_FIXED = 3
_DRIVE_CDROM = 5


def _windows_drive_roots() -> list[tuple[str, int]]:  # pragma: no cover - Windows only
    """Drive letters and their type. Neither call touches the disk."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    mask = kernel32.GetLogicalDrives()
    roots = []
    for i in range(26):
        if mask & (1 << i):
            root = f"{chr(65 + i)}:\\"
            roots.append((root, int(kernel32.GetDriveTypeW(root))))
    return roots


def _windows_volume_info(root: str) -> tuple[str, int, int]:  # pragma: no cover - Windows only
    """(filesystem, total bytes, used bytes). Blocks while the disk does not answer."""
    import ctypes
    import shutil

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    with contextlib.suppress(Exception):
        # No "insert a disk" / "drive not ready" message box from this thread.
        old = ctypes.c_uint()
        kernel32.SetThreadErrorMode(0x0001, ctypes.byref(old))
    fs_name = ctypes.create_unicode_buffer(64)
    ok = kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(root), None, 0, None, None, None, fs_name, 64,
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), f"GetVolumeInformationW({root})")
    usage = shutil.disk_usage(root)
    return fs_name.value, usage.total, usage.used


def volume_entries(roots, probe) -> list[dict]:
    """
    Logical volume dicts for ``roots`` (``[(root, drive_type)]``).

    ``probe(root)`` returns ``(fs, total, used)``. It runs with a timeout: a
    volume that does not answer (old disk, damaged filesystem) is listed with
    ``responding=False`` instead of freezing the whole list. A volume whose
    probe fails at once (empty card reader, CD drive without a disc) is left out.
    """
    disks: list[dict] = []
    for root, drive_type in roots:
        if drive_type not in (_DRIVE_REMOVABLE, _DRIVE_FIXED, _DRIVE_CDROM):
            continue
        device = root.rstrip("\\")
        iface = "USB" if drive_type == _DRIVE_REMOVABLE else "SATA/NVMe"
        try:
            done, info = call_with_timeout(f"volume-{device}", lambda r=root: probe(r),
                                           _VOLUME_TIMEOUT_S)
        except Exception:
            continue
        if not done:
            disks.append({
                "device": device,
                "name": f"Disque Local ({device}) — ne répond pas",
                "size_gb": 0.0,
                "used_gb": 0.0,
                "size_bytes": 0,
                "used_bytes": 0,
                "fs": "",
                "model": "Volume (ne répond pas)",
                "interface": iface,
                "kind": "logical",
                "responding": False,
            })
            continue
        fs, total, used = info
        disks.append({
            "device": device,
            "name": f"Disque Local ({device})",
            "size_gb": _gb(total),
            "used_gb": _gb(used),
            "size_bytes": total,
            "used_bytes": used,
            "fs": fs,
            "model": f"Volume {fs}",
            "interface": iface,
            "kind": "logical",
            "responding": True,
        })
    return disks


def _windows_disk_number(letter: str) -> int | None:  # pragma: no cover - Windows only
    """Physical disk number of a drive letter (IOCTL_STORAGE_GET_DEVICE_NUMBER)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateFileW(f"\\\\.\\{letter[0]}:", 0, 3, None, 3, 0, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return None
    try:
        buf = (wintypes.DWORD * 3)()
        returned = wintypes.DWORD()
        ok = kernel32.DeviceIoControl(handle, 0x2D1080, None, 0, ctypes.byref(buf),
                                      ctypes.sizeof(buf), ctypes.byref(returned), None)
        return int(buf[1]) if ok else None
    finally:
        kernel32.CloseHandle(handle)


def _windows_partitions_fallback() -> dict:  # pragma: no cover - Windows only
    """Letters → disk numbers without the Storage service, one letter at a time."""
    parts, unmapped = [], []
    for root, drive_type in _windows_drive_roots():
        if drive_type not in (_DRIVE_REMOVABLE, _DRIVE_FIXED):
            continue
        letter = root[0]
        stuck = _stuck.get(f"volume-{letter}:")
        if stuck is not None and stuck.is_alive():
            unmapped.append(f"{letter}:")
            continue
        try:
            done, num = call_with_timeout(f"devnum-{letter}", lambda x=letter: _windows_disk_number(x), 3.0)
        except Exception:
            done, num = True, None
        if done and num is not None:
            parts.append({"DiskNumber": num, "DriveLetter": letter})
        else:
            unmapped.append(f"{letter}:")
    system = None
    sys_letter = (os.environ.get("SYSTEMDRIVE") or "C:")[0].upper()
    for part in parts:
        if part["DriveLetter"].upper() == sys_letter:
            system = part["DiskNumber"]
    return {"partitions": parts, "system": system, "unmapped": unmapped}


def _windows_physical_fallback() -> list[dict]:  # pragma: no cover - Windows only
    """PhysicalDrive0..15 measured directly when WMI does not answer."""
    from app.core.platform import _win_ioctl_length

    found = []
    for n in range(_MAX_PHYSICAL_PROBE):
        path = f"\\\\.\\PhysicalDrive{n}"
        try:
            done, size = call_with_timeout(f"phys-{n}", lambda p=path: _win_ioctl_length(p), 3.0)
        except Exception:
            continue
        if done and size:
            found.append({"Index": n, "Model": "modèle inconnu", "Size": size})
    return found


def _windows_physical_payload() -> dict:  # pragma: no cover - Windows only
    disks_proc = _run_powershell(_PS_DISKS)
    parts_proc = _run_powershell(_PS_PARTITIONS)
    disks = _collect_json(disks_proc, _DISKS_TIMEOUT_S)
    parts = _collect_json(parts_proc, _PARTITIONS_TIMEOUT_S)
    if disks is None:
        _log.warning("Win32_DiskDrive did not answer; probing PhysicalDrive0-%d",
                     _MAX_PHYSICAL_PROBE - 1)
        disks = _windows_physical_fallback()
    if isinstance(parts, dict):
        payload = {"partitions": parts.get("partitions"), "system": parts.get("system")}
    else:
        _log.warning("Get-Partition did not answer; mapping drive letters one by one")
        payload = _windows_partitions_fallback()
    payload["disks"] = disks
    return payload


class DiskDetector:
    @staticmethod
    def list_disks() -> list[dict]:
        """Returns the logical volumes detected on the system."""
        if sys.platform == "win32":
            try:
                return volume_entries(_windows_drive_roots(), _windows_volume_info)
            except Exception as exc:
                _log.warning("Volume listing failed: %s", exc)
                return []

        try:
            if sys.platform == "darwin":
                volumes = posix_disks.list_macos_volumes(
                    posix_disks.diskutil("list"), posix_disks.macos_info_cache()
                )
            else:
                volumes = posix_disks.list_linux_volumes(posix_disks.linux_mounts())
            if volumes:
                return volumes
        except Exception as exc:
            _log.warning("Volume listing failed: %s", exc)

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
                    "used_bytes": used_bytes,
                    "fs": part.fstype,
                    "mountpoint": part.mountpoint,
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
        (unreadable partition table, unknown filesystem, …) and even when a
        dying disk blocks the Storage service ("Gestion des disques" stuck on
        "Connexion au service de disque virtuel").
        """
        if sys.platform == "win32":
            try:
                return parse_windows_physical(_windows_physical_payload())
            except Exception as exc:
                _log.warning("Physical disk listing failed: %s", exc)
                return []
        if sys.platform.startswith("linux"):
            disks = list_linux_block_devices()
            system = posix_disks.backing_devices("/", sys.platform)
            for disk in disks:
                disk["is_system"] = posix_disks.device_name(disk["device"]) in system
            return disks
        if sys.platform == "darwin":
            return posix_disks.list_macos_disks(
                posix_disks.diskutil("list"), posix_disks.macos_info_cache()
            )
        return []
