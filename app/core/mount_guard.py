"""
Lumina - keep Windows away from a fragile disk while it is being imaged.

When an old disk is plugged in, Windows gives its partition a drive letter and
mounts the filesystem: Explorer, the indexer, the antivirus and AutoPlay then
read it again and again. On a disk with weak sectors those reads block for
minutes ("Gestion des disques" stuck on "Connexion au service de disque
virtuel") and wear the disk while Lumina tries to copy it.

The protection uses ``mountvol``, which talks to the Mount Manager and never
touches the filesystem, so it works even while the volume does not answer:

* ``mountvol K: /D`` removes the letter of the disk's volumes (and the letter
  Windows remembers for them);
* ``mountvol /N`` stops Windows from mounting new volumes, so the volume gets
  no letter when the disk is plugged in again.

``mountvol /E`` turns automatic mounting back on. A marker file records that
Lumina turned it off, so the next start restores it even after a crash.
"""

from __future__ import annotations

import contextlib
import logging
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

from app.core.platform import settings_dir

_log = logging.getLogger("lumina.mount_guard")

_MOUNTMGR_KEY = r"SYSTEM\CurrentControlSet\Services\mountmgr"
_TIMEOUT_S = 20

Runner = Callable[[list[str]], int]


def _default_runner(cmd: list[str]) -> int:  # pragma: no cover - Windows only
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=_TIMEOUT_S,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        _log.warning("%s → %s %s", " ".join(cmd), proc.returncode,
                     (proc.stdout or proc.stderr or "").strip()[:200])
    return proc.returncode


def _marker() -> Path:
    return Path(settings_dir()) / "automount_disabled.flag"


def supported() -> bool:
    return sys.platform == "win32"


def automount_enabled() -> bool | None:
    """True/False from the registry, None when it cannot be read."""
    if not supported():
        return None
    try:  # pragma: no cover - Windows only
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _MOUNTMGR_KEY) as key:
            try:
                value, _ = winreg.QueryValueEx(key, "NoAutoMount")
            except FileNotFoundError:
                return True
        return int(value) == 0
    except Exception as exc:  # pragma: no cover - Windows only
        _log.warning("Cannot read NoAutoMount: %s", exc)
        return None


def _normalise(letters: Iterable[str]) -> list[str]:
    out = []
    for letter in letters:
        text = str(letter).strip().rstrip("\\")
        if text and text[0].isalpha() and text[0].upper() not in out:
            out.append(text[0].upper())
    return [f"{x}:" for x in out]


def protect(letters: Iterable[str], runner: Runner | None = None,
            marker: Path | None = None) -> tuple[bool, list[str]]:
    """
    Remove ``letters`` and turn automatic mounting off.

    Returns ``(automount_off, failed_letters)``. The system drive is never
    touched.
    """
    run = runner or _default_runner
    flag = marker or _marker()
    system = (_system_letter() or "C:").upper()
    failed: list[str] = []
    for letter in _normalise(letters):
        if letter == system:
            continue
        try:
            if run(["mountvol", letter, "/D"]) != 0:
                failed.append(letter)
        except Exception as exc:
            _log.warning("mountvol %s /D failed: %s", letter, exc)
            failed.append(letter)
    if automount_enabled() is False and runner is None:
        return True, failed  # already off by the user's own choice: leave it alone
    try:
        off = run(["mountvol", "/N"]) == 0
    except Exception as exc:
        _log.warning("mountvol /N failed: %s", exc)
        off = False
    if off:
        with contextlib.suppress(OSError):
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text("Lumina turned automatic mounting off; mountvol /E restores it.\n",
                            encoding="utf-8")
    return off, failed


def restore(runner: Runner | None = None, marker: Path | None = None) -> bool:
    """Turn automatic mounting back on if Lumina turned it off. True when done or not needed."""
    flag = marker or _marker()
    if not flag.exists():
        return True
    run = runner or _default_runner
    try:
        ok = run(["mountvol", "/E"]) == 0
    except Exception as exc:
        _log.warning("mountvol /E failed: %s", exc)
        ok = False
    if ok:
        with contextlib.suppress(OSError):
            flag.unlink()
    return ok


def _system_letter() -> str | None:
    import os

    value = os.environ.get("SYSTEMDRIVE") or ""
    return value[:2] if value else None
