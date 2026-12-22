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

import contextlib
import logging
import os
import shlex
import sys
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import subprocess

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


def request_elevation(argv: list[str] | None = None) -> bool:
    """
    Start Lumina again with administrator rights; True when it was started.

    Windows shows its UAC prompt, macOS its password dialog, Linux the one of
    polkit (``pkexec``). On the last two the new process belongs to root and
    starts with an almost empty environment: what it needs to open its window
    and to find the user's folders is passed after ``--elevated``.
    """
    import subprocess

    argv = list(sys.argv if argv is None else argv)
    if PLATFORM == "win32":
        import ctypes

        params = " ".join(f'"{a}"' for a in argv)
        shell = ctypes.windll.shell32  # type: ignore[attr-defined]
        return int(shell.ShellExecuteW(None, "runas", sys.executable, params, None, 1)) > 32

    command = [*_own_command(argv), "--elevated", *_user_context()]
    try:
        if PLATFORM == "darwin":
            line = shlex.join(command) + " >/dev/null 2>&1 &"
            quoted = line.replace("\\", "\\\\").replace('"', '\\"')
            script = (
                f'do shell script "{quoted}" with prompt '
                '"Lumina a besoin de votre mot de passe pour lire les disques." '
                "with administrator privileges"
            )
            return subprocess.run(["/usr/bin/osascript", "-e", script], check=False).returncode == 0
        return _started_by_pkexec(subprocess.Popen(["pkexec", *command]))
    except OSError as exc:
        _log.warning("[platform] cannot ask for administrator rights: %s", exc)
        return False


def _own_command(argv: list[str]) -> list[str]:
    if appimage := os.environ.get("APPIMAGE"):
        return [appimage, *argv[1:]]  # root cannot read the user's AppImage mount
    if getattr(sys, "frozen", False):
        return [sys.executable, *argv[1:]]
    return [sys.executable, os.path.abspath(argv[0]), *argv[1:]]


# What the elevated process may take over from the user's session.
_SESSION_VARS = (
    "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "LANG", "QT_QPA_PLATFORM", "QT_SCALE_FACTOR",
)  # fmt: skip


def _user_context() -> list[str]:
    context = {k: v for k in _SESSION_VARS if (v := os.environ.get(k))}
    if "DISPLAY" in context and "XAUTHORITY" not in context:
        default = os.path.expanduser("~/.Xauthority")
        if os.path.exists(default):
            context["XAUTHORITY"] = default
    wayland = context.get("WAYLAND_DISPLAY")
    if wayland and not wayland.startswith("/"):
        # An absolute path: root has another runtime folder.
        context["WAYLAND_DISPLAY"] = os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), wayland)
    context["LUMINA_UID"] = str(os.getuid())
    return [f"{k}={v}" for k, v in context.items()]


def _started_by_pkexec(proc: subprocess.Popen) -> bool:
    """
    Wait for the answer to the password dialog. pkexec turns into Lumina once
    allowed (same process id), and ends when the user refuses.
    """
    while proc.poll() is None:
        try:
            with open(f"/proc/{proc.pid}/cmdline", "rb") as f:
                words = f.read().split(b"\0")[:2]
        except OSError:
            words = []
        if any(words) and b"pkexec" not in map(os.path.basename, words):
            return True
        time.sleep(0.1)
    return proc.returncode == 0


def adopt_user_session(argv: list[str]) -> list[str]:
    """
    Called first at start-up: apply what ``--elevated`` carries, and use the
    home folder of the person who started Lumina rather than root's. Returns
    *argv* without those arguments.
    """
    if "--elevated" in argv:
        at = argv.index("--elevated")
        for item in argv[at + 1 :]:
            name, _, value = item.partition("=")
            if name in _SESSION_VARS or (name == "LUMINA_UID" and value.isdigit()):
                os.environ[name] = value
        argv = argv[:at]
    if PLATFORM != "win32":
        if getattr(sys, "frozen", False):
            # PyInstaller points this to its own libraries: the system tools
            # Lumina starts (fsck, smartctl, xdg-open) must not load them.
            original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
            os.environ.pop("LD_LIBRARY_PATH", None)
            if original:
                os.environ["LD_LIBRARY_PATH"] = original
        if user := _real_user():
            os.environ["HOME"] = user[2]
    return argv


def _real_user() -> tuple[int, int, str] | None:
    """``(uid, gid, home)`` of who asked root to run Lumina."""
    if PLATFORM == "win32" or os.geteuid() != 0:
        return None
    import pwd

    for name in ("LUMINA_UID", "PKEXEC_UID", "SUDO_UID"):
        value = os.environ.get(name, "")
        if value.isdigit() and int(value) != 0:
            try:
                entry = pwd.getpwuid(int(value))
            except KeyError:
                continue
            return entry.pw_uid, entry.pw_gid, entry.pw_dir
    return None


def give_to_user(path: str | os.PathLike[str]) -> None:
    """Files written by the elevated process belong to the user, not to root."""
    if user := _real_user():
        with contextlib.suppress(OSError):  # FAT and exFAT have no owners
            os.lchown(path, user[0], user[1])


def give_folder_to_user(folder: str | os.PathLike[str]) -> None:
    if _real_user():
        give_to_user(folder)
        for root, folders, files in os.walk(folder):
            for name in (*folders, *files):
                give_to_user(os.path.join(root, name))


def make_dirs(folder: str | os.PathLike[str]) -> None:
    """``os.makedirs`` whose new folders belong to the user."""
    missing = []
    path = os.path.abspath(folder)
    while path and not os.path.exists(path):
        missing.append(path)
        path = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    for path in missing:
        give_to_user(path)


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
    if PLATFORM == "darwin":
        size = _mac_ioctl_length(path)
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


_DKIOCGETBLOCKSIZE = 0x40046418
_DKIOCGETBLOCKCOUNT = 0x40086419


def _mac_ioctl_length(path: str) -> int:
    """``lseek`` gives 0 for a disk on macOS too."""
    import fcntl
    import struct

    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError as exc:
        _log.warning("[platform] cannot open %s to measure it: %s", path, exc)
        return 0
    try:
        size = struct.unpack("=I", fcntl.ioctl(fd, _DKIOCGETBLOCKSIZE, bytes(4)))[0]
        count = struct.unpack("=Q", fcntl.ioctl(fd, _DKIOCGETBLOCKCOUNT, bytes(8)))[0]
        return int(size * count)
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
