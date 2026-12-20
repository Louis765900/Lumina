"""
Lumina — Platform abstraction layer.

Provides OS-agnostic access to:
  - Admin/root privilege detection and elevation
  - Raw device path conversion
  - Settings and log directory resolution
  - Disk listing (supplements psutil)
  - SMART data command selection

Supported platforms: win32, darwin, linux
"""
from __future__ import annotations

import logging
import os
import sys

_log = logging.getLogger("lumina.recovery")

PLATFORM = sys.platform  # "win32" | "darwin" | "linux"


def is_admin() -> bool:
    """Return True if the process has administrative/root privileges."""
    if PLATFORM == "win32":
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    # POSIX (Linux + macOS)
    return os.geteuid() == 0


def request_elevation(script_path: str) -> None:
    """
    Re-launch the current process with elevated privileges.
    On Windows: ShellExecuteW runas.
    On macOS: osascript with administrator privileges dialog.
    On Linux: advise the user to run with sudo/pkexec (no auto-relaunch).
    """
    if PLATFORM == "win32":
        import ctypes
        ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, script_path, None, 1
        )
    elif PLATFORM == "darwin":
        import subprocess
        apple_script = (
            f'do shell script "python3 {script_path}" with administrator privileges'
        )
        subprocess.Popen(["osascript", "-e", apple_script])
    else:
        # Linux — cannot auto-elevate GUI apps; log a message
        _log.warning(
            "[platform] Root required. Re-run with: sudo %s %s",
            sys.executable, script_path,
        )


def to_raw_device(device: str) -> str:
    """
    Convert a user-facing device path to the OS-specific raw device path.

    Windows: "C:" -> "\\\\.\\C:"
    Linux:   "/dev/sda" -> "/dev/sda" (unchanged)
    macOS:   "/dev/disk0" -> "/dev/rdisk0" (raw character device)

    A regular file (a disk image) is returned unchanged on every platform:
    "D:\\images\\maxtor.img" must not become the whole D: volume.
    """
    dev = device.strip()
    if os.path.isfile(dev):
        return dev
    if PLATFORM == "win32":
        if dev.startswith("\\\\.\\") or dev.startswith("\\\\?\\"):
            return dev
        if len(dev) >= 2 and dev[1] == ":":
            if dev[2:] not in ("", "\\", "/"):
                raise ValueError(f"Not a drive or an existing image file: {dev!r}")
            return f"\\\\.\\{dev[0].upper()}:"
        if dev.startswith("\\\\"):
            return dev
        raise ValueError(f"Invalid Windows device path: {dev!r}")
    elif PLATFORM == "darwin":
        # Prefer /dev/rdisk* (raw) over /dev/disk* (buffered)
        if dev.startswith("/dev/disk"):
            return dev.replace("/dev/disk", "/dev/rdisk", 1)
        return dev
    else:
        # Linux — path is already the raw device
        return dev


def settings_dir() -> str:
    """Return the platform-appropriate directory for Lumina settings."""
    if PLATFORM == "win32":
        appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
        return os.path.join(appdata, "Lumina")
    elif PLATFORM == "darwin":
        return os.path.join(
            os.path.expanduser("~"), "Library", "Application Support", "Lumina"
        )
    else:
        # Linux — XDG Base Directory spec
        xdg = os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config"))
        return os.path.join(xdg, "lumina")


def app_dir() -> str:
    """
    Folder that holds ``logs/`` on Windows: the folder of ``Lumina.exe`` when
    frozen, the project root otherwise. A one-file executable runs from a
    temporary folder deleted on exit, so ``__file__`` must not be used there.
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def log_dir() -> str:
    """Return the platform-appropriate directory for Lumina logs."""
    if PLATFORM == "win32":
        return os.path.join(app_dir(), "logs")
    elif PLATFORM == "darwin":
        return os.path.join(
            os.path.expanduser("~"), "Library", "Logs", "Lumina"
        )
    else:
        xdg_data = os.environ.get(
            "XDG_DATA_HOME", os.path.join(os.path.expanduser("~"), ".local", "share")
        )
        return os.path.join(xdg_data, "lumina", "logs")


def smart_command(disk_device: str) -> list[str]:
    """
    Return the shell command to retrieve S.M.A.R.T. data for *disk_device*.
    Returns an empty list if no supported tool is available.
    """
    if PLATFORM == "win32":
        return [
            "powershell", "-Command",
            "Get-CimInstance Win32_DiskDrive | ConvertTo-Json",
        ]
    else:
        # smartctl (smartmontools) — available on Linux and macOS
        return ["smartctl", "-a", disk_device, "--json"]


def fsck_command(device: str) -> list[str]:
    """Return the filesystem check command for the given device."""
    if PLATFORM == "win32":
        # Extract drive letter from device like "C:" or "\\\\.\\C:"
        if len(device) >= 2 and device[1] == ":":
            letter = device[0].upper()
        elif device.startswith("\\\\.\\") and len(device) >= 6:
            letter = device[4].upper()
        else:
            letter = device[0].upper() if device else "C"
        return ["chkdsk", f"{letter}:", "/scan"]
    elif PLATFORM == "darwin":
        dev = to_raw_device(device) if not device.startswith("/dev/rdisk") else device
        return ["diskutil", "verifyVolume", dev]
    else:
        return ["fsck", "-n", device]


# ── Device size ───────────────────────────────────────────────────────────────

_IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C


def device_size(path: str) -> int:
    """
    Return the size in bytes of a regular file, a raw device or a volume.

    Windows raw devices (``\\\\.\\PhysicalDriveN``, ``\\\\.\\E:``) report 0 through
    ``lseek(SEEK_END)``, so they are measured with IOCTL_DISK_GET_LENGTH_INFO.
    Returns 0 when the size cannot be determined.
    """
    try:
        if os.path.isfile(path):
            return os.path.getsize(path)
    except OSError:
        pass

    if PLATFORM == "win32":
        size = _win_ioctl_length(path)
        if size > 0:
            return size

    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError as exc:
        _log.warning("[platform] cannot open %s to measure it: %s", path, exc)
        return 0
    try:
        return max(0, os.lseek(fd, 0, os.SEEK_END))
    except OSError:
        return 0
    finally:
        os.close(fd)


def _win_ioctl_length(path: str) -> int:  # pragma: no cover - Windows only
    try:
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
        generic_read = 0x80000000
        share_rw = 0x1 | 0x2
        open_existing = 3
        handle = kernel32.CreateFileW(path, generic_read, share_rw, None, open_existing, 0, None)
        invalid = wintypes.HANDLE(-1).value
        if not handle or handle == invalid:
            return 0
        try:
            length = ctypes.c_longlong(0)
            returned = wintypes.DWORD(0)
            ok = kernel32.DeviceIoControl(
                handle, _IOCTL_DISK_GET_LENGTH_INFO, None, 0,
                ctypes.byref(length), ctypes.sizeof(length), ctypes.byref(returned), None,
            )
            return int(length.value) if ok else 0
        finally:
            kernel32.CloseHandle(handle)
    except Exception as exc:
        _log.debug("[platform] IOCTL length failed for %s: %s", path, exc)
        return 0
