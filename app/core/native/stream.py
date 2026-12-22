"""
Lumina - deep scan of a physical disk with the Rust engine.

    pump thread      reads the disk in order, sends each block to the helper
    Rust helper      finds the signatures
    calling thread   checks each candidate and builds the file entries

The blocks stay in memory until their candidates are checked, so the disk is
read once and its heads do not go back for every candidate. On Windows raw
disks have no read cache: letting the helper read the disk itself would mean
one extra physical read per candidate.

Files are delivered as they are found. If the helper fails, the scan can go on
with the Python engine from ``NativeStreamError.resume_offset``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import subprocess
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from app.core.file_carver import ClaimSet
from app.core.imaging import DeviceStalledError
from app.core.native.client import NativeScanClient, NativeScanError, NativeUnavailableError
from app.core.native.device import ALIGN, DeviceLostError, DeviceReader
from app.core.native.protocol import (
    NativeBlockDone,
    NativeCandidate,
    NativeCandidateBatch,
    NativeError,
    NativeEvent,
    NativeFinished,
    NativeSignature,
    build_stream_close_command,
    build_stream_data_command,
    build_stream_open_command,
    parse_event_line,
)

if TYPE_CHECKING:
    from app.core.file_carver import FileCarver

_log = logging.getLogger("lumina.native")

BLOCK_SIZE = 4 * 1024 * 1024
BLOCKS_IN_FLIGHT = 8  # read ahead: 32 MiB of memory
# Seen at once by the format checks, which read further through the ring. The
# larger one is for the formats that only end at a footer.
VALIDATION_WINDOW = 256 * 1024
FOOTER_WINDOW = 4 * 1024 * 1024
_PRECHECK = 8 * 1024
_HELPER_TIMEOUT_S = 60.0

ScanEnd = Literal["done", "stopped", "lost", "stalled"]


class NativeStreamError(NativeScanError):
    """The helper failed. Everything before ``resume_offset`` was scanned."""

    def __init__(self, message: str, resume_offset: int) -> None:
        super().__init__(message)
        self.resume_offset = resume_offset


@dataclass(frozen=True)
class StreamSummary:
    end: ScanEnd
    bytes_scanned: int
    files: int
    candidates: int
    duration_s: float
    bad_bytes: int
    bad_zones: int
    message: str = ""

    @property
    def mbps(self) -> float:
        return self.bytes_scanned / 1048576 / self.duration_s if self.duration_s > 0 else 0.0


class _Ring:
    """Consecutive blocks of the disk still in memory."""

    def __init__(self) -> None:
        self._blocks: dict[int, bytes] = {}
        self._lock = threading.Condition()

    def add(self, offset: int, data: bytes) -> None:
        with self._lock:
            self._blocks[offset] = data
            self._lock.notify_all()

    def wait_new(self, timeout: float) -> None:
        with self._lock:
            self._lock.wait(timeout)

    def get(self, offset: int) -> bytes | None:
        with self._lock:
            return self._blocks.get(offset)

    def drop_before(self, offset: int) -> None:
        with self._lock:
            for start in [s for s in self._blocks if s < offset]:
                del self._blocks[start]

    def read(self, offset: int, length: int) -> bytes | None:
        """The part of the range held in memory from *offset* on, or None."""
        parts: list[bytes] = []
        end = offset + length
        with self._lock:
            start = next((s for s, b in self._blocks.items() if s <= offset < s + len(b)), None)
            while start is not None and offset < end:
                block = self._blocks.get(start)
                if block is None:
                    break
                part = block[offset - start : end - start]
                parts.append(part)
                start += len(block)
                offset = start
        return b"".join(parts) if parts else None


def carve_device(
    path: str,
    carver: FileCarver,
    *,
    on_file: Callable[[dict], None],
    on_progress: Callable[[int], None] | None = None,
    on_bad: Callable[[int, int], None] | None = None,
    stop_flag: Callable[[], bool] | None = None,
    pause_flag: Callable[[], bool] | None = None,
    dedup_check: Callable[[int, int], bool] | None = None,
    counter: dict[str, int] | None = None,
    claims: ClaimSet | None = None,
    client: NativeScanClient | None = None,
    reader: DeviceReader | None = None,
    block_size: int = BLOCK_SIZE,
) -> StreamSummary:
    """
    Scan the whole of *path* (a physical disk, a volume or an image file).

    Every callback runs in the calling thread, except *on_bad*
    (``(offset, zone_number)``), called from the reading thread.
    """
    client = client or NativeScanClient(engine="native")
    if not client.available():
        raise NativeUnavailableError(f"native helper not found: {client.helper_path()}")
    if block_size % ALIGN:
        raise ValueError("block_size must be a multiple of 4096")
    own_reader = reader is None
    reader = reader or DeviceReader(path, on_bad=on_bad)
    try:
        scan = _StreamScan(
            path=path,
            carver=carver,
            reader=reader,
            command=client.command(),
            block_size=block_size,
            on_file=on_file,
            on_progress=on_progress,
            stop_flag=stop_flag or (lambda: False),
            pause_flag=pause_flag or (lambda: False),
            dedup_check=dedup_check,
            counter=counter if counter is not None else {},
            claims=claims if claims is not None else ClaimSet(),
        )
        return scan.run()
    finally:
        if own_reader:
            reader.close()


class _StreamScan:
    def __init__(
        self,
        *,
        path: str,
        carver: FileCarver,
        reader: DeviceReader,
        command: Sequence[str],
        block_size: int,
        on_file: Callable[[dict], None],
        on_progress: Callable[[int], None] | None,
        stop_flag: Callable[[], bool],
        pause_flag: Callable[[], bool],
        dedup_check: Callable[[int, int], bool] | None,
        counter: dict[str, int],
        claims: ClaimSet,
    ) -> None:
        self._path = path
        self._carver = carver
        self._reader = reader
        self._command = list(command)
        self._block_size = block_size
        self._on_file = on_file
        self._on_progress = on_progress
        self._stop_flag = stop_flag
        self._pause_flag = pause_flag
        self._dedup_check = dedup_check
        self._counter = counter
        self._claims = claims
        self._request_id = uuid.uuid4().hex
        self._signatures = {
            sid: NativeSignature(sid, ext, header)
            for sid, ext, header in carver.native_signature_records()
        }
        self._ring = _Ring()
        self._slots = threading.Semaphore(BLOCKS_IN_FLIGHT)
        self._quit = threading.Event()
        self._events: queue.Queue[NativeEvent | Exception | None] = queue.Queue()
        self._waiting: deque[tuple[int, int, list[NativeCandidate]]] = deque()
        self._sent = 0  # blocks sent to the helper / answered by it
        self._answered = 0
        # Set by the pump when it ends: offset reached, and why.
        self._read_end: int | None = None
        self._read_error: Exception | None = None
        self._done_until = 0
        self._files = 0
        self._candidates = 0

    # ── Main loop (calling thread) ───────────────────────────────────────────

    def run(self) -> StreamSummary:
        started = time.monotonic()
        try:
            proc = subprocess.Popen(
                self._command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except OSError as exc:
            raise NativeUnavailableError(f"failed to start native helper: {exc}") from exc
        pump = threading.Thread(target=self._pump, args=(proc,), name="lumina-disk", daemon=True)
        listen = threading.Thread(
            target=self._listen, args=(proc,), name="lumina-native-stdout", daemon=True
        )
        end: ScanEnd = "done"
        try:
            listen.start()
            pump.start()
            stopped = self._consume()
            if stopped:
                end = "stopped"
            elif isinstance(self._read_error, DeviceStalledError):
                end = "stalled"
            elif isinstance(self._read_error, DeviceLostError):
                end = "lost"
            elif self._read_error is not None:
                raise self._read_error
        finally:
            self._quit.set()
            self._slots.release()  # wake the pump if it waits for room
            if proc.poll() is None:
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=2.0)
            # A read may be stuck in the disk: the thread is then left behind.
            pump.join(timeout=2.0)
            listen.join(timeout=2.0)
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    with contextlib.suppress(OSError, ValueError):
                        pipe.close()
        duration = time.monotonic() - started
        summary = StreamSummary(
            end=end,
            bytes_scanned=self._done_until,
            files=self._files,
            candidates=self._candidates,
            duration_s=duration,
            bad_bytes=self._reader.bad_bytes,
            bad_zones=self._reader.bad_zones,
            message=str(self._read_error or ""),
        )
        _log.info(
            "Native device scan of %s: %s, %d file(s), %d candidate(s), %.0f MB/s, "
            "%d unreadable byte(s) in %d zone(s).",
            self._path,
            summary.end,
            summary.files,
            summary.candidates,
            summary.mbps,
            summary.bad_bytes,
            summary.bad_zones,
        )
        return summary

    def _consume(self) -> bool:
        """Handle events until the last block is checked. True when stopped."""
        block_candidates: list[NativeCandidate] = []
        last_activity = time.monotonic()
        while True:
            if self._stop_flag():
                return True
            if not self._process_ready():
                return True
            if self._read_end is not None and self._done_until >= self._read_end:
                return False
            try:
                event = self._events.get(timeout=0.1)
            except queue.Empty:
                now = time.monotonic()
                if self._sent == self._answered or self._pause_flag():
                    last_activity = now  # waiting for the disk, not for the helper
                elif now - last_activity > _HELPER_TIMEOUT_S:
                    raise self._failure("native helper stopped answering") from None
                continue
            last_activity = time.monotonic()
            if event is None:
                raise self._failure("native helper closed unexpectedly")
            if isinstance(event, Exception):
                raise self._failure(str(event)) from event
            if isinstance(event, NativeError):
                raise self._failure(f"{event.code}: {event.message}")
            if isinstance(event, NativeCandidateBatch):
                block_candidates.extend(event.items)
            elif isinstance(event, NativeBlockDone):
                self._answered += 1
                self._check_block(event, block_candidates)
                self._waiting.append((event.offset, event.length, block_candidates))
                block_candidates = []
            elif isinstance(event, NativeFinished):
                continue

    def _check_block(self, event: NativeBlockDone, items: list[NativeCandidate]) -> None:
        expected = (
            self._waiting[-1][0] + self._waiting[-1][1] if self._waiting else self._done_until
        )
        if event.offset != expected or event.candidates != len(items):
            raise self._failure(f"native helper answered out of order at {event.offset}")
        low, high = event.offset - 4096, event.offset + event.length
        for item in items:
            sig = self._signatures.get(item.signature_id)
            if sig is None or not low <= item.offset < high:
                raise self._failure(f"native helper sent an invalid candidate at {item.offset}")

    def _failure(self, message: str) -> NativeStreamError:
        return NativeStreamError(message, self._done_until)

    def _process_ready(self) -> bool:
        """Check the blocks whose next block is in memory. False when stopped."""
        while self._waiting:
            offset, length, items = self._waiting[0]
            after = offset + length
            end = self._read_end
            if self._ring.get(after) is None and not (end is not None and after >= end):
                return True
            if not self._process(offset, items):
                return False
            self._waiting.popleft()
            self._done_until = after
            self._ring.drop_before(offset)  # keep one block behind for files that start there
            self._slots.release()
            if self._on_progress is not None:
                self._on_progress(min(100, after * 100 // self._reader.size))
        return True

    def _process(self, offset: int, items: list[NativeCandidate]) -> bool:
        self._candidates += len(items)
        block = self._ring.get(offset) or b""
        # A container before its contents; the longest signature first.
        items.sort(key=lambda c: (c.offset, -len(self._signatures[c.signature_id].header)))
        for n, item in enumerate(items):
            if n % 64 == 0 and self._stop_flag():
                return False
            if self._claims.contains(item.offset):
                continue
            idx = item.offset - offset
            if idx >= 0 and idx + _PRECHECK <= len(block):
                head, at = block, idx
            else:
                head, at = self._ring.read(item.offset, _PRECHECK) or b"", 0
            if self._carver.quick_reject(item.signature_id, head, at):
                continue
            base = max(0, item.offset - 4)
            window = (
                FOOTER_WINDOW
                if self._carver.needs_footer(item.signature_id)
                else VALIDATION_WINDOW
            )
            data = self._ring.read(base, window)
            if data is None:
                base, data = item.offset, self._ring.read(item.offset, window) or b""
            info, _reason = self._carver.build_file_info_from_candidate(
                signature_id=item.signature_id,
                candidate_offset=item.offset,
                data=data,
                data_base_offset=base,
                device=self._path,
                counter=self._counter,
                dedup_check=self._dedup_check,
                source="native_carver",
                read_at=self._read_at,
                claims=self._claims,
            )
            if info is not None:
                self._files += 1
                self._on_file(info)
        return True

    def _read_at(self, offset: int, length: int) -> bytes:
        # Blocks the pump is about to load anyway: wait instead of sending the
        # disk's heads there and back.
        coming = self._done_until + (BLOCKS_IN_FLIGHT - 1) * self._block_size
        end = min(offset + length, self._reader.size)
        while not self._stop_flag():
            held = self._ring.read(offset, length)
            if held is not None and offset + len(held) >= end:
                return held
            if end > coming or offset < self._done_until or self._read_end is not None:
                return self._reader.read_at(offset, length)
            self._ring.wait_new(0.05)
        return b""

    # ── Helper threads ───────────────────────────────────────────────────────

    def _pump(self, proc: subprocess.Popen[bytes]) -> None:
        """Read the disk in order and send every block to the helper."""
        assert proc.stdin is not None
        pos = 0
        try:
            opening = build_stream_open_command(self._request_id, list(self._signatures.values()))
            proc.stdin.write(opening.encode() + b"\n")
            while pos < self._reader.size:
                self._slots.acquire()
                while self._pause_flag() and not self._quit.wait(0.1):
                    pass
                if self._quit.is_set():
                    return
                data = self._reader.read_block(pos, self._block_size, self._quit.is_set)
                if self._quit.is_set():
                    return
                self._ring.add(pos, data)
                header = build_stream_data_command(self._request_id, pos, len(data))
                self._sent += 1
                pos += len(data)
                proc.stdin.write(header.encode() + b"\n")
                proc.stdin.write(data)
                proc.stdin.flush()
            proc.stdin.write(build_stream_close_command(self._request_id).encode() + b"\n")
            proc.stdin.flush()
        except (DeviceStalledError, DeviceLostError) as exc:
            self._read_error = exc
        except (OSError, ValueError) as exc:
            # The pipe closed: the listener reports the helper's end.
            _log.debug("Native pump ended at %d: %s", pos, exc)
            return
        except Exception as exc:  # thread boundary: reported by run()
            self._read_error = exc
        self._read_end = pos

    def _listen(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if line.strip():
                    self._events.put(parse_event_line(line.decode("utf-8"), self._request_id))
        except Exception as exc:  # thread boundary: propagate through the queue
            self._events.put(exc)
        finally:
            self._events.put(None)
