"""
Lumina - reading a physical disk for the native engine.

``DeviceReader`` reads a disk once, in order, and keeps going on a damaged one:

  * reads are aligned to 4 KiB (raw devices refuse anything else) and never go
    past the end of the disk;
  * a block that fails is read again in 64 KiB steps; what stays unreadable is
    returned as zeros, and consecutive failures skip further ahead (1 MiB at
    most) so a dead zone does not take days;
  * a disk that was unplugged raises ``DeviceLostError``, one that no longer
    answers raises ``DeviceStalledError``: the scan ends with what it found.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import threading
from collections.abc import Callable

from app.core.disk_detector import call_with_timeout
from app.core.imaging import DeviceStalledError, FileSource, ImageSource, _TimedReader
from app.core.platform import device_size

_log = logging.getLogger("lumina.native")

ALIGN = 4096
SALVAGE_STEP = 64 * 1024
MAX_SKIP = 1024 * 1024
READ_TIMEOUT_S = 60.0
# Failures in a row before checking that the disk is still plugged in.
_CHECK_EVERY = 8

# Windows: not ready, no such device, device not connected.
_WIN_GONE = frozenset({21, 433, 1167})
# Windows, at the very end of a volume: sector not found, end of file, bad parameter.
_WIN_END = frozenset({27, 38, 87})
_ERRNO_GONE = frozenset({errno.ENODEV, errno.ENXIO})


class DeviceLostError(OSError):
    """The disk was unplugged (or replaced) during the scan."""


class DeviceReader:
    """Aligned, fault-tolerant reads. Safe to call from two threads."""

    def __init__(
        self,
        path: str,
        size: int | None = None,
        *,
        timeout_s: float = READ_TIMEOUT_S,
        open_source: Callable[[str, int], ImageSource] | None = None,
        on_bad: Callable[[int, int], None] | None = None,
    ) -> None:
        self.path = path
        self.size = size if size else device_size(path)
        if self.size <= 0:
            raise OSError(f"cannot measure {path}")
        self._timeout = timeout_s
        self._open = open_source or (lambda p, s: FileSource(p, size=s))
        self._source = self._open(path, self.size)
        self._reader = _TimedReader(self._source, timeout_s)
        self._lock = threading.Lock()
        self._on_bad = on_bad
        self._skip = 0  # current jump inside a bad zone, 0 after a good read
        self._failures = 0
        self._bad_until = 0  # end of the bad zone being crossed
        self.bad_bytes = 0
        self.bad_zones = 0
        self.stalled = False

    # ── Random access (checking candidates) ──────────────────────────────────

    def read_at(self, offset: int, length: int) -> bytes:
        """Up to *length* bytes; empty when they cannot be read."""
        if offset < 0 or length <= 0 or offset >= self.size or self.stalled:
            return b""
        length = min(length, self.size - offset)
        base = offset - offset % ALIGN
        end = min(self.size, -(-(offset + length) // ALIGN) * ALIGN)
        try:
            data = self._raw(base, end - base)
        except (OSError, DeviceStalledError):
            return b""
        return data[offset - base : offset - base + length]

    # ── Sequential access (the scan) ─────────────────────────────────────────

    def read_block(self, offset: int, length: int, stop: Callable[[], bool]) -> bytes:
        """
        The bytes at an aligned *offset*, always ``min(length, size - offset)``
        long. Unreadable parts are zeros. A stop ends the read early (zeros).
        """
        length = min(length, self.size - offset)
        if length <= 0:
            return b""
        if not self._skip:
            try:
                data = self._raw(offset, length)
                self._failures = 0
                return data
            except DeviceStalledError:
                raise
            except OSError as exc:
                self._failed(offset, exc)
        return self._salvage(offset, length, stop)

    def _salvage(self, offset: int, length: int, stop: Callable[[], bool]) -> bytes:
        out = bytearray(length)
        pos, end = offset, offset + length
        pos = min(end, max(pos, self._bad_until))  # the jump may cross into this block
        while pos < end and not stop():
            step = min(SALVAGE_STEP, end - pos)
            try:
                out[pos - offset : pos - offset + step] = self._raw(pos, step)
                self._skip = self._failures = 0
                pos += step
            except DeviceStalledError:
                raise
            except OSError as exc:
                if getattr(exc, "winerror", None) in _WIN_END and self.size - pos <= MAX_SKIP:
                    break  # Windows hides the last sectors of a volume: not a damage
                self._failed(pos, exc)
                self._skip = min(MAX_SKIP, self._skip * 2 or SALVAGE_STEP)
                jump = min(self._skip, self.size - pos)
                self._mark_bad(pos, jump)
                pos += jump
        return bytes(out)

    def _mark_bad(self, pos: int, length: int) -> None:
        if pos != self._bad_until or not self.bad_zones:
            self.bad_zones += 1
            _log.warning("Unreadable zone at %d on %s", pos, self.path)
            if self._on_bad is not None:
                self._on_bad(pos, self.bad_zones)
        self.bad_bytes += length
        self._bad_until = pos + length

    def _failed(self, offset: int, exc: OSError) -> None:
        self._failures += 1
        gone = exc.errno in _ERRNO_GONE or getattr(exc, "winerror", None) in _WIN_GONE
        if not gone and self._failures % _CHECK_EVERY:
            return
        # Still there? A USB adapter that reset also needs a new handle.
        try:
            done, found = call_with_timeout(
                f"reopen-{self.path}",
                lambda: (device_size(self.path), self._open(self.path, self.size)),
                self._timeout,
            )
        except OSError as reopen_exc:
            raise DeviceLostError(f"{self.path}: {reopen_exc}") from exc
        if not done:
            self.stalled = True
            raise DeviceStalledError(f"{self.path} ne répond plus.") from exc
        size, source = found
        if size != self.size:
            source.close()
            raise DeviceLostError(f"{self.path}: size is now {size}, was {self.size}") from exc
        with self._lock:
            old_reader, old_source = self._reader, self._source
            self._source = source
            self._reader = _TimedReader(source, self._timeout)
        old_reader.close()
        old_source.close()
        _log.info("Reopened %s after %d failure(s) at %d", self.path, self._failures, offset)

    def _raw(self, offset: int, length: int) -> bytes:
        # One request at a time: the timeout must not count another read's wait.
        with self._lock:
            try:
                return self._reader.read_at(offset, length)
            except DeviceStalledError:
                self.stalled = True
                raise

    def close(self) -> None:
        self._reader.close()
        if not self.stalled:  # closing a handle stuck in a read would block too
            with contextlib.suppress(OSError):
                self._source.close()
