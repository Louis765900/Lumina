"""
Lumina — Disk imaging (ddrescue-style).

Copies a whole device (physical disk, logical volume or file) to an image file
while touching the source as little as possible. This is the safe first step
for an old or failing disk: read it once, then run every scan on the image.

Strategy (same idea as GNU ddrescue):

1. ``copy``  — forward pass in large blocks. A block that fails is marked
   *non-trimmed* and the imager jumps ahead (the jump doubles on consecutive
   failures). Slow-but-successful reads also trigger a jump, because slow
   areas are usually weak areas. Skipped areas stay *non-tried*.
2. ``fill``  — forward pass over the remaining *non-tried* areas, no jumps.
3. ``split`` — every *non-trimmed* block is re-read sector by sector, so a
   single bad sector costs 512 bytes instead of a whole block.
4. ``retry`` — bad sectors are re-read ``retries`` more times.

With ``priority_files=True`` a ``files`` pass runs first: the filesystem of
the disk is read (through the image when that part is already copied), and
the photos and videos are copied, completed and split before anything else,
then the documents. On a disk that may not last, the files that matter are
saved first; the usual passes then copy the rest.

Progress is persisted in a JSON *map file* next to the image, so an
interrupted run (stop button, unplugged adapter, crash) resumes where it
left off without re-reading what was already rescued.

Unreadable sectors are left as zeros in the image.

The module has no Qt dependency: the UI dialog and the CLI both drive
:class:`DiskImager` through callbacks.
"""

from __future__ import annotations

import bisect
import contextlib
import json
import logging
import os
import queue
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, cast

from app.core.platform import PLATFORM, device_size, give_to_user
from app.core.posix_disks import writes_on_source

_log = logging.getLogger("lumina.imaging")

# ── Map status codes (same letters as ddrescue mapfiles) ─────────────────────
NON_TRIED = "?"
NON_TRIMMED = "*"
FINISHED = "+"
BAD = "-"
_STATUSES = (NON_TRIED, NON_TRIMMED, FINISHED, BAD)

MAP_VERSION = 1
DEFAULT_SECTOR_SIZE = 512
DEFAULT_BLOCK_SIZE = 1024 * 1024  # 1 MiB per read in the copy pass
DEFAULT_RETRIES = 1
DEFAULT_SLOW_READ_S = 2.0  # a successful read slower than this = weak area
DEFAULT_READ_TIMEOUT_S = 60.0  # no answer at all for this long = device stalled
_MIN_SKIP = 64 * 1024
# Files pass: how much the filesystem walk may read from the disk itself, and
# how many read errors it may meet, before the walk gives up (a damaged
# directory can point anywhere).
_PLAN_READ_BUDGET = 512 * 1024 * 1024
_PLAN_ERROR_BUDGET = 200
_MERGE_GAP = 256 * 1024  # file pieces closer than this are copied in one go

# Photos and videos (copied first), then documents and music.
MEDIA_TYPES = frozenset(
    [
        "JPG",
        "JPEG",
        "JPE",
        "JFIF",
        "PNG",
        "GIF",
        "BMP",
        "TIF",
        "TIFF",
        "HEIC",
        "HEIF",
        "WEBP",
        "PSD",
        "CRW",
        "CR2",
        "CR3",
        "NEF",
        "NRW",
        "ORF",
        "RAF",
        "RW2",
        "PEF",
        "ARW",
        "SR2",
        "SRF",
        "DNG",
        "X3F",
        "KDC",
        "DCR",
        "MRW",
        "AVI",
        "MOV",
        "QT",
        "MP4",
        "M4V",
        "MPG",
        "MPEG",
        "MPE",
        "M1V",
        "M2V",
        "VOB",
        "MTS",
        "M2TS",
        "TS",
        "MOD",
        "TOD",
        "3GP",
        "3G2",
        "WMV",
        "ASF",
        "FLV",
        "MKV",
        "WEBM",
        "DIVX",
        "XVID",
        "RM",
        "RMVB",
    ]
)
DOCUMENT_TYPES = frozenset(
    [
        "DOC",
        "DOCX",
        "DOT",
        "RTF",
        "ODT",
        "WPS",
        "WPD",
        "XLS",
        "XLSX",
        "ODS",
        "PPT",
        "PPTX",
        "PPS",
        "ODP",
        "PDF",
        "PUB",
        "PST",
        "MDB",
        "ACCDB",
        "MP3",
        "WMA",
        "M4A",
        "OGG",
        "FLAC",
        "AAC",
        "WAV",
        "MID",
    ]
)
_MAP_SAVE_INTERVAL_S = 2.0
_PROGRESS_INTERVAL_S = 0.25


class ImagingError(Exception):
    """Fatal, user-facing imaging error (bad destination, no space, …)."""


class DeviceStalledError(ImagingError):
    """The source stopped answering. The map is saved; the run can resume."""


# ─────────────────────────────────────────────────────────────────────────────
#  Range map
# ─────────────────────────────────────────────────────────────────────────────


class RangeMap:
    """
    Status of every byte of the source, stored as contiguous, non-overlapping
    ``(start, end, status)`` ranges covering ``[0, size)``. Adjacent ranges
    with the same status are always merged, so a clean disk stays one entry.
    """

    def __init__(self, size: int, status: str = NON_TRIED) -> None:
        if size < 0:
            raise ValueError("size must be >= 0")
        self.size = size
        self._starts: list[int] = [0] if size else []
        self._ranges: list[tuple[int, int, str]] = [(0, size, status)] if size else []

    # ── Mutation ──────────────────────────────────────────────────────────

    def set(self, start: int, length: int, status: str) -> None:
        if status not in _STATUSES:
            raise ValueError(f"unknown status {status!r}")
        end = min(self.size, start + length)
        start = max(0, start)
        if end <= start:
            return

        # Index of the first range that ends after `start`.
        i = bisect.bisect_right(self._starts, start) - 1
        i = max(i, 0)
        j = i
        while j < len(self._ranges) and self._ranges[j][0] < end:
            j += 1

        new: list[tuple[int, int, str]] = []
        first_s, _first_e, first_st = self._ranges[i]
        if first_s < start:
            new.append((first_s, start, first_st))
        new.append((start, end, status))
        _last_s, last_e, last_st = self._ranges[j - 1]
        if last_e > end:
            new.append((end, last_e, last_st))

        # Merge with neighbours outside the replaced slice.
        if i > 0 and self._ranges[i - 1][2] == new[0][2]:
            i -= 1
            new[0] = (self._ranges[i][0], new[0][1], new[0][2])
        if j < len(self._ranges) and self._ranges[j][2] == new[-1][2]:
            new[-1] = (new[-1][0], self._ranges[j][1], new[-1][2])
            j += 1

        merged: list[tuple[int, int, str]] = []
        for r in new:
            if merged and merged[-1][2] == r[2]:
                merged[-1] = (merged[-1][0], r[1], r[2])
            else:
                merged.append(r)

        self._ranges[i:j] = merged
        self._starts[i:j] = [r[0] for r in merged]

    # ── Queries ───────────────────────────────────────────────────────────

    def ranges(self) -> list[tuple[int, int, str]]:
        return list(self._ranges)

    def iter_status(self, status: str) -> Iterator[tuple[int, int]]:
        """Yield ``(start, end)`` of every range with `status` (snapshot)."""
        for s, e, st in list(self._ranges):
            if st == status:
                yield s, e

    def total(self, status: str) -> int:
        return sum(e - s for s, e, st in self._ranges if st == status)

    def segments(self, start: int, end: int) -> list[tuple[int, int, str]]:
        """The ranges overlapping ``[start, end)``, clipped to it."""
        start = max(0, start)
        end = min(self.size, end)
        if end <= start:
            return []
        out: list[tuple[int, int, str]] = []
        i = max(0, bisect.bisect_right(self._starts, start) - 1)
        while i < len(self._ranges):
            s, e, st = self._ranges[i]
            if s >= end:
                break
            if e > start:
                out.append((max(s, start), min(e, end), st))
            i += 1
        return out

    def status_at(self, offset: int) -> str:
        i = bisect.bisect_right(self._starts, offset) - 1
        return self._ranges[i][2]

    # ── Serialisation ─────────────────────────────────────────────────────

    def to_list(self) -> list[list]:
        return [[s, e - s, st] for s, e, st in self._ranges]

    @classmethod
    def from_list(cls, size: int, items: list) -> RangeMap:
        rm = cls(size)
        pos = 0
        for item in items:
            start, length, status = int(item[0]), int(item[1]), str(item[2])
            if start != pos or length <= 0 or status not in _STATUSES:
                raise ValueError("map ranges are not contiguous or invalid")
            rm.set(start, length, status)
            pos = start + length
        if pos != size:
            raise ValueError("map ranges do not cover the whole source")
        return rm


# ─────────────────────────────────────────────────────────────────────────────
#  Sources
# ─────────────────────────────────────────────────────────────────────────────


class ImageSource(Protocol):
    size: int

    def read_at(self, offset: int, length: int) -> bytes: ...

    def close(self) -> None: ...


class FileSource:
    """Read-only access to a raw device or a file through ``os.read``."""

    def __init__(self, path: str, size: int | None = None) -> None:
        self.path = path
        self._fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        self.size = size if size is not None else device_size(path)

    def read_at(self, offset: int, length: int) -> bytes:
        os.lseek(self._fd, offset, os.SEEK_SET)
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = os.read(self._fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) < length:
            raise OSError(f"short read at offset {offset}: {len(data)}/{length} bytes")
        return data

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self._fd)


class _TimedReader:
    """
    Runs every read on one helper thread so that a device that stops answering
    (common with dying drives behind USB bridges) cannot freeze the imager
    forever. After a timeout the helper thread is abandoned (it may stay
    blocked inside the OS call) and every later read raises.
    """

    def __init__(self, source: ImageSource, timeout_s: float) -> None:
        self._source = source
        self._timeout = timeout_s
        self._requests: queue.Queue = queue.Queue()
        self._dead = False
        self._thread = threading.Thread(target=self._loop, name="lumina-imager-read", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            item = self._requests.get()
            if item is None:
                return
            offset, length, reply = item
            try:
                reply.put((True, self._source.read_at(offset, length)))
            except BaseException as exc:  # forwarded to the caller
                reply.put((False, exc))

    def read_at(self, offset: int, length: int) -> bytes:
        if self._dead:
            raise DeviceStalledError("Le disque source ne répond plus.")
        reply: queue.Queue = queue.Queue(maxsize=1)
        self._requests.put((offset, length, reply))
        try:
            ok, value = reply.get(timeout=self._timeout)
        except queue.Empty:
            self._dead = True
            raise DeviceStalledError(
                f"Le disque source ne répond plus (aucune réponse en {self._timeout:.0f} s "
                f"à l'offset {offset})."
            ) from None
        if ok:
            return bytes(value)
        raise value

    def close(self) -> None:
        if not self._dead:
            self._requests.put(None)


class _ImageView:
    """
    The source as the filesystem parsers see it during the files pass.

    Parts already in the image are read from the image. Other parts are read
    from the disk once, written to the image and marked in the map, so
    nothing read here is ever read again. A block that fails is re-read
    sector by sector right away (directories and allocation tables are worth
    it); sectors that stay unreadable come back as zeros.

    Never raises to the parser (parsers swallow errors and would keep
    reading): past its budget, after a stop or once the disk stalled, it
    returns zeros and the walk ends by itself.
    """

    def __init__(
        self,
        imager: DiskImager,
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
        read_budget: int = _PLAN_READ_BUDGET,
        error_budget: int = _PLAN_ERROR_BUDGET,
    ) -> None:
        assert imager._map is not None
        self._imager = imager
        self._map = imager._map
        self._reader = reader
        self._out_fd = out_fd
        self._progress_cb = progress_cb
        self._stop = stop
        self.size = self._map.size
        self.read_budget = read_budget
        self.error_budget = error_budget
        self.device_bytes = 0
        self.errors = 0
        self.stalled: DeviceStalledError | None = None
        self.exhausted = False

    def _closed(self) -> bool:
        if self.stalled is not None or self.exhausted:
            return True
        if self._stop():
            return True
        if self.device_bytes >= self.read_budget or self.errors >= self.error_budget:
            _log.warning(
                "files: filesystem walk stopped (read %d B from the disk, %d errors).",
                self.device_bytes,
                self.errors,
            )
            self.exhausted = True
            return True
        return False

    def read_at(self, offset: int, length: int) -> bytes:
        end = min(self.size, offset + length)
        if offset < 0 or offset >= end:
            return b""
        for a, b, st in self._map.segments(offset, end):
            if st in (FINISHED, BAD) or self._closed():
                continue
            if st == NON_TRIED:
                self._fetch(a, b)
            else:  # NON_TRIMMED: tried in a large block before
                self._split(a, b)
        return self._read_image(offset, end - offset)

    def _fetch(self, start: int, end: int) -> None:
        imager = self._imager
        pos = start
        while pos < end and not self._closed():
            length = min(imager.block_size, end - pos)
            imager._position = pos
            t0 = imager._clock()
            try:
                data = self._reader.read_at(pos, length)
            except DeviceStalledError as exc:
                self.stalled = exc
                return
            except OSError as exc:
                imager._read_errors += 1
                self.errors += 1
                self._map.set(pos, length, NON_TRIMMED)
                _log.warning(
                    "files: read error @%d (%d B) after %.1fs: %s",
                    pos,
                    length,
                    imager._clock() - t0,
                    exc,
                )
                self._split(pos, pos + length)
            else:
                imager._write(self._out_fd, pos, data)
                self._map.set(pos, length, FINISHED)
            self.device_bytes += length
            pos += length
            imager._tick(self._progress_cb)

    def _split(self, start: int, end: int) -> None:
        imager = self._imager
        pos = start
        while pos < end and not self._closed():
            length = min(imager.sector_size, end - pos)
            before = imager._read_errors
            try:
                imager._read_sector(self._reader, self._out_fd, pos, length)
            except DeviceStalledError as exc:
                self.stalled = exc
                return
            self.errors += imager._read_errors - before
            self.device_bytes += length
            pos += length
            imager._tick(self._progress_cb)

    def _read_image(self, offset: int, length: int) -> bytes:
        os.lseek(self._out_fd, offset, os.SEEK_SET)
        parts: list[bytes] = []
        got = 0
        while got < length:
            chunk = os.read(self._out_fd, length - got)
            if not chunk:
                break
            parts.append(chunk)
            got += len(chunk)
        data = b"".join(parts)
        return data + bytes(length - len(data))

    def close(self) -> None:
        pass


def _file_spans(info: dict, size: int, sector: int) -> list[tuple[int, int]]:
    """Sector-aligned ``(start, end)`` byte spans of a file found on the disk."""
    runs = info.get("data_runs") or []
    if not runs and info.get("offset") is not None:
        n = int(info.get("size_bytes") or int(info.get("size_kb") or 0) * 1024)
        runs = [(int(info["offset"]), n)]
    spans: list[tuple[int, int]] = []
    for start, length in runs:
        start, length = int(start), int(length)
        if length <= 0 or start < 0 or start >= size:
            continue
        a = start - start % sector
        b = min(size, -(-(start + length) // sector) * sector)
        if b > a:
            spans.append((a, b))
    return spans


def _merge_spans(spans: list[tuple[int, int]], gap: int) -> list[tuple[int, int]]:
    """Sort spans and join those closer than `gap` bytes."""
    out: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + gap:
            if b > out[-1][1]:
                out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


# ─────────────────────────────────────────────────────────────────────────────
#  Progress / result
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class ImagingProgress:
    phase: str
    position: int
    size: int
    rescued: int
    bad: int
    non_tried: int
    non_trimmed: int
    read_errors: int
    rate_bps: float
    elapsed_s: float
    # Files pass: photos and videos found on the disk, and how much of them is
    # already in the image (0 when the pass is off or found nothing).
    media_files: int = 0
    media_bytes: int = 0
    media_saved: int = 0

    @property
    def percent(self) -> float:
        """Share of the source already resolved (rescued or confirmed bad)."""
        if self.size <= 0:
            return 100.0
        return 100.0 * (self.rescued + self.bad) / self.size


@dataclass
class ImagingResult:
    completed: bool
    stopped: bool
    size: int
    rescued: int
    bad: int
    read_errors: int
    elapsed_s: float
    image_path: str
    map_path: str
    bad_ranges: list[tuple[int, int]] = field(default_factory=list)


_ProgressCb = Callable[[ImagingProgress], None] | None
_StopFlag = Callable[[], bool]


# ─────────────────────────────────────────────────────────────────────────────
#  Destination checks
# ─────────────────────────────────────────────────────────────────────────────


def default_map_path(image_path: str | Path) -> Path:
    return Path(str(image_path) + ".map.json")


def check_destination(
    source: str,
    image_path: str | Path,
    source_size: int,
    *,
    source_letters: tuple[str, ...] = (),
    resume: bool = False,
) -> None:
    """
    Raise :class:`ImagingError` when the image must not be written there.

    * the image cannot be the source itself;
    * it cannot live on a volume of the source disk (``source_letters`` are
      the drive letters of the partitions of a physical source disk);
    * there must be enough free space for the whole image.
    """
    dest = Path(image_path).expanduser()
    try:
        dest_resolved = dest.resolve(strict=False)
    except OSError:
        dest_resolved = Path(os.path.abspath(str(dest)))

    if dest_resolved.is_dir():
        raise ImagingError("La destination doit être un fichier image, pas un dossier.")

    src = source.strip()
    src_path = Path(src)
    try:
        if src_path.is_file() and src_path.resolve() == dest_resolved:
            raise ImagingError("L'image ne peut pas écraser la source.")
    except OSError:
        pass

    dest_drive = dest_resolved.drive.upper()
    blocked = {letter.upper().rstrip("\\")[:2] for letter in source_letters if letter}
    upper = src.upper().rstrip("\\")
    for prefix in ("\\\\.\\", "\\\\?\\"):
        if upper.startswith(prefix):
            upper = upper[len(prefix) :]
    if len(upper) == 2 and upper[1] == ":":
        blocked.add(upper)
    if dest_drive and dest_drive in blocked:
        raise ImagingError(
            f"L'image ne peut pas être enregistrée sur le disque source ({dest_drive}). "
            "Choisissez un autre disque."
        )

    parent = dest_resolved.parent
    if not parent.exists():
        raise ImagingError(f"Le dossier de destination n'existe pas : {parent}")
    if writes_on_source(src, parent, PLATFORM):
        raise ImagingError(
            "Ce dossier se trouve sur le disque source. Choisissez un dossier d'un autre disque."
        )
    already = dest_resolved.stat().st_size if (resume and dest_resolved.exists()) else 0
    free = shutil.disk_usage(parent).free
    needed = max(0, source_size - already)
    if free < needed:
        raise ImagingError(
            f"Espace insuffisant : {needed / 1e9:.1f} Go nécessaires, "
            f"{free / 1e9:.1f} Go libres sur la destination."
        )


# ─────────────────────────────────────────────────────────────────────────────
#  Imager
# ─────────────────────────────────────────────────────────────────────────────


class DiskImager:
    """
    Copy `source` into `image_path`, tracking progress in `map_path`.

    `reader` lets tests inject a fake source; by default the source path is
    opened read-only with :class:`FileSource`.
    """

    def __init__(
        self,
        source: str,
        image_path: str | Path,
        *,
        map_path: str | Path | None = None,
        block_size: int = DEFAULT_BLOCK_SIZE,
        sector_size: int = DEFAULT_SECTOR_SIZE,
        retries: int = DEFAULT_RETRIES,
        slow_read_s: float = DEFAULT_SLOW_READ_S,
        read_timeout_s: float = DEFAULT_READ_TIMEOUT_S,
        resume: bool = True,
        priority_files: bool = False,
        reader: ImageSource | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if sector_size <= 0 or block_size < sector_size or block_size % sector_size:
            raise ValueError("block_size must be a positive multiple of sector_size")
        self.source = source
        self.image_path = Path(image_path)
        self.map_path = Path(map_path) if map_path else default_map_path(image_path)
        self.block_size = block_size
        self.sector_size = sector_size
        self.retries = max(0, retries)
        self.slow_read_s = slow_read_s
        self.read_timeout_s = read_timeout_s
        self.resume = resume
        self.priority_files = priority_files
        self._reader_override = reader
        self._clock = clock

        self._map: RangeMap | None = None
        self._read_errors = 0
        self._phase = "copy"
        self._position = 0
        self._started = 0.0
        self._rescued_at_start = 0
        self._last_progress = 0.0
        self._last_save = 0.0
        self._media_targets: list[tuple[int, int]] = []
        self._media_files = 0
        self._media_bytes = 0
        self._media_saved_cache = (0.0, 0)

    # ── Public API ────────────────────────────────────────────────────────

    @property
    def map(self) -> RangeMap | None:
        return self._map

    def run(
        self,
        progress_cb: Callable[[ImagingProgress], None] | None = None,
        stop_flag: Callable[[], bool] | None = None,
    ) -> ImagingResult:
        stop = stop_flag or (lambda: False)
        raw: ImageSource = self._reader_override or FileSource(self.source)
        size = int(raw.size)
        if size <= 0:
            raw.close()
            raise ImagingError(
                "Impossible de déterminer la taille de la source. "
                "Vérifiez que le disque est bien branché et que Lumina est lancé "
                "en administrateur."
            )
        if size % self.sector_size:
            _log.warning("Source size %d is not a multiple of %d.", size, self.sector_size)

        try:
            self._map, fresh = self._load_or_create_map(size)
            out_fd = self._open_output(size, fresh=fresh)
        except BaseException:
            raw.close()
            raise
        reader = _TimedReader(raw, self.read_timeout_s)

        self._started = self._clock()
        self._rescued_at_start = self._map.total(FINISHED)
        self._last_save = self._started
        stopped = False
        _log.info(
            "imaging_start source=%s image=%s size=%d resume_rescued=%d",
            self.source,
            self.image_path,
            size,
            self._rescued_at_start,
        )

        try:
            phases: tuple[str, ...] = ("copy", "fill", "split", "retry")
            if self.priority_files:
                phases = ("files", *phases)
            for phase in phases:
                self._phase = phase
                getattr(self, f"_pass_{phase}")(reader, out_fd, progress_cb, stop)
                if stop():
                    stopped = True
                    break
        except DeviceStalledError:
            self._save_map(force=True)
            _log.error("imaging_stalled position=%d", self._position)
            raise
        finally:
            with contextlib.suppress(OSError):
                os.fsync(out_fd)
            os.close(out_fd)
            reader.close()
            raw.close()
            self._save_map(force=True)

        self._emit(progress_cb, force=True)
        result = self._result(stopped)
        _log.info(
            "imaging_end completed=%s stopped=%s rescued=%d bad=%d errors=%d elapsed=%.1fs",
            result.completed,
            result.stopped,
            result.rescued,
            result.bad,
            result.read_errors,
            result.elapsed_s,
        )
        return result

    # ── Passes ────────────────────────────────────────────────────────────

    def _pass_files(
        self,
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
    ) -> None:
        """Copy the photos and videos first, then the documents (see module doc)."""
        assert self._map is not None
        self._phase = "files_scan"
        self._emit(progress_cb, force=True)
        media, documents = self._plan_files(reader, out_fd, progress_cb, stop)
        if stop() or not (media or documents):
            return
        self._phase = "files"
        self._emit(progress_cb, force=True)
        for spans in (media, documents):
            if not spans:
                continue
            self._copy_spans(self._spans_with(spans, NON_TRIED), reader, out_fd, progress_cb, stop)
            if stop():
                return
            self._fill_spans(self._spans_with(spans, NON_TRIED), reader, out_fd, progress_cb, stop)
            if stop():
                return
            if spans is media:
                # A photo with a hole is lost: find the readable sectors of
                # the photos now rather than after the whole disk.
                self._split_spans(
                    self._spans_with(spans, NON_TRIMMED),
                    reader,
                    out_fd,
                    progress_cb,
                    stop,
                )
                if stop():
                    return
        _log.info("files: photos, videos and documents copied first.")
        self._emit(progress_cb, force=True)

    def _plan_files(
        self,
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
    ) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        """Walk the filesystem(s) of the disk: spans of the media and document files."""
        from app.core.fs_parser import detect_fs

        assert self._map is not None
        size = self._map.size
        view = _ImageView(self, reader, out_fd, progress_cb, stop)
        media: list[tuple[int, int]] = []
        documents: list[tuple[int, int]] = []
        counts = [0, 0]

        def _found(info: dict) -> None:
            ftype = str(info.get("type") or "").upper().lstrip(".")
            if ftype in MEDIA_TYPES:
                target, k = media, 0
            elif ftype in DOCUMENT_TYPES:
                target, k = documents, 1
            else:
                return
            if info.get("deleted") and int(info.get("integrity") or 0) < 50:
                return  # overwritten: those clusters belong to another file now
            spans = _file_spans(info, size, self.sector_size)
            if not spans:
                return
            target.extend(spans)
            counts[k] += 1

        parser = None
        try:
            # The parsers read through read_aligned(), which accepts the view.
            parser = detect_fs(self.source, cast(int, view))
            if parser is not None:
                parser.enumerate_files(lambda: view._closed(), lambda _p: None, _found)
        except Exception as exc:  # a parser bug must never stop the copy
            _log.warning("files: filesystem walk failed: %s", exc)
        if view.stalled is not None:
            raise view.stalled
        if stop():
            return [], []
        if parser is None:
            _log.info("files: no filesystem recognised, plain copy.")
            return [], []

        exact = _merge_spans(media, 0)
        media_spans = _merge_spans(exact, _MERGE_GAP)
        doc_spans = _merge_spans(documents, _MERGE_GAP)
        self._media_targets = exact
        self._media_files = counts[0]
        self._media_bytes = sum(b - a for a, b in exact)
        self._media_saved_cache = (0.0, 0)
        _log.info(
            "files: %s — %d photos/videos (%d B, %d spans), %d documents (%d spans); "
            "walk read %d B from the disk with %d errors.",
            parser.name,
            counts[0],
            self._media_bytes,
            len(media_spans),
            counts[1],
            len(doc_spans),
            view.device_bytes,
            view.errors,
        )
        return media_spans, doc_spans

    def _spans_with(
        self,
        spans: list[tuple[int, int]],
        status: str,
    ) -> Iterator[tuple[int, int]]:
        """Parts of `spans` that have `status`, looked up as the copy reaches them."""
        assert self._map is not None
        for start, end in spans:
            for a, b, st in self._map.segments(start, end):
                if st == status:
                    yield a, b

    def _media_saved(self, fresh: bool = False) -> int:
        """Bytes of the photos and videos already in the image (recounted every second)."""
        if not self._media_targets or self._map is None:
            return 0
        now = self._clock()
        stamp, value = self._media_saved_cache
        if not fresh and stamp and now - stamp < 1.0:
            return value
        value = sum(
            b - a
            for start, end in self._media_targets
            for a, b, st in self._map.segments(start, end)
            if st == FINISHED
        )
        self._media_saved_cache = (now, value)
        return value

    def _pass_copy(
        self,
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
    ) -> None:
        assert self._map is not None
        self._copy_spans(self._map.iter_status(NON_TRIED), reader, out_fd, progress_cb, stop)

    def _copy_spans(
        self,
        spans: Iterable[tuple[int, int]],
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
    ) -> None:
        """Forward copy of `spans` in large blocks, jumping ahead after errors."""
        assert self._map is not None
        skip = 0
        for start, end in spans:
            pos = start
            while pos < end:
                if stop():
                    return
                length = min(self.block_size, end - pos)
                self._position = pos
                t0 = self._clock()
                try:
                    data = reader.read_at(pos, length)
                except DeviceStalledError:
                    raise
                except OSError as exc:
                    self._read_errors += 1
                    self._map.set(pos, length, NON_TRIMMED)
                    _log.warning(
                        "%s: read error @%d (%d B) after %.1fs: %s",
                        self._phase,
                        pos,
                        length,
                        self._clock() - t0,
                        exc,
                    )
                    skip = max(_MIN_SKIP, skip * 2) if skip else _MIN_SKIP
                    skip = min(skip, self._max_skip())
                    pos += length + self._align(skip)
                else:
                    self._write(out_fd, pos, data)
                    self._map.set(pos, length, FINISHED)
                    pos += length
                    if self._clock() - t0 > self.slow_read_s:
                        _log.info(
                            "%s: slow read @%d (%.1fs), skipping ahead",
                            self._phase,
                            pos - length,
                            self._clock() - t0,
                        )
                        skip = max(_MIN_SKIP, skip * 2) if skip else _MIN_SKIP
                        skip = min(skip, self._max_skip())
                        pos += self._align(skip)
                    else:
                        skip = 0
                self._tick(progress_cb)

    def _pass_fill(
        self,
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
    ) -> None:
        assert self._map is not None
        self._fill_spans(self._map.iter_status(NON_TRIED), reader, out_fd, progress_cb, stop)

    def _fill_spans(
        self,
        spans: Iterable[tuple[int, int]],
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
    ) -> None:
        """Forward copy of `spans`, no jumps."""
        assert self._map is not None
        for start, end in spans:
            pos = start
            while pos < end:
                if stop():
                    return
                length = min(self.block_size, end - pos)
                self._position = pos
                t0 = self._clock()
                try:
                    data = reader.read_at(pos, length)
                except DeviceStalledError:
                    raise
                except OSError as exc:
                    self._read_errors += 1
                    self._map.set(pos, length, NON_TRIMMED)
                    _log.warning(
                        "%s: read error @%d (%d B) after %.1fs: %s",
                        self._phase,
                        pos,
                        length,
                        self._clock() - t0,
                        exc,
                    )
                else:
                    self._write(out_fd, pos, data)
                    self._map.set(pos, length, FINISHED)
                pos += length
                self._tick(progress_cb)

    def _pass_split(
        self,
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
    ) -> None:
        assert self._map is not None
        self._split_spans(self._map.iter_status(NON_TRIMMED), reader, out_fd, progress_cb, stop)

    def _split_spans(
        self,
        spans: Iterable[tuple[int, int]],
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
    ) -> None:
        """Sector-by-sector read of `spans`."""
        assert self._map is not None
        for start, end in spans:
            pos = start
            while pos < end:
                if stop():
                    return
                length = min(self.sector_size, end - pos)
                self._read_sector(reader, out_fd, pos, length)
                pos += length
                self._tick(progress_cb)

    def _pass_retry(
        self,
        reader: _TimedReader,
        out_fd: int,
        progress_cb: _ProgressCb,
        stop: _StopFlag,
    ) -> None:
        assert self._map is not None
        for attempt in range(1, self.retries + 1):
            bad = list(self._map.iter_status(BAD))
            if not bad:
                return
            _log.info("retry pass %d/%d over %d bad range(s)", attempt, self.retries, len(bad))
            for start, end in bad:
                pos = start
                while pos < end:
                    if stop():
                        return
                    length = min(self.sector_size, end - pos)
                    self._read_sector(reader, out_fd, pos, length)
                    pos += length
                    self._tick(progress_cb)

    def _read_sector(self, reader: _TimedReader, out_fd: int, pos: int, length: int) -> None:
        assert self._map is not None
        self._position = pos
        t0 = self._clock()
        try:
            data = reader.read_at(pos, length)
        except DeviceStalledError:
            raise
        except OSError as exc:
            self._read_errors += 1
            self._map.set(pos, length, BAD)
            _log.info(
                "%s: bad sector @%d after %.1fs: %s",
                self._phase,
                pos,
                self._clock() - t0,
                exc,
            )
        else:
            self._write(out_fd, pos, data)
            self._map.set(pos, length, FINISHED)

    # ── Helpers ───────────────────────────────────────────────────────────

    def _max_skip(self) -> int:
        assert self._map is not None
        return max(_MIN_SKIP, min(256 * 1024 * 1024, self._map.size // 100))

    def _align(self, n: int) -> int:
        return (n // self.sector_size) * self.sector_size

    def _write(self, fd: int, pos: int, data: bytes) -> None:
        os.lseek(fd, pos, os.SEEK_SET)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]

    def _open_output(self, size: int, *, fresh: bool) -> int:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
        fd = os.open(str(self.image_path), flags, 0o644)
        try:
            give_to_user(self.image_path)
            if fresh:
                # Never keep bytes from an older image: unreadable sectors must be zeros.
                os.ftruncate(fd, 0)
            if os.fstat(fd).st_size != size:
                os.ftruncate(fd, size)
        except OSError:
            os.close(fd)
            raise
        return fd

    def _load_or_create_map(self, size: int) -> tuple[RangeMap, bool]:
        """Return ``(map, fresh)``; `fresh` means the image must start empty."""
        image_exists = self.image_path.exists()
        if self.resume and self.map_path.exists():
            try:
                payload = json.loads(self.map_path.read_text(encoding="utf-8"))
                if int(payload.get("size", -1)) != size:
                    raise ValueError("source size changed")
                if int(payload.get("sector_size", self.sector_size)) != self.sector_size:
                    raise ValueError("sector size changed")
                if not image_exists:
                    raise ValueError("image file missing")
                rm = RangeMap.from_list(size, payload["ranges"])
                _log.info("Resuming from map %s (%d B rescued).", self.map_path, rm.total(FINISHED))
                return rm, False
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ImagingError(
                    f"Impossible de reprendre : la carte {self.map_path.name} ne correspond pas "
                    f"à cette source ({exc}). Choisissez un autre fichier image."
                ) from exc
        if image_exists and not self.resume:
            # Fresh run over an existing image: start the map from scratch.
            _log.info("Overwriting existing image %s.", self.image_path)
        return RangeMap(size), True

    def _save_map(self, *, force: bool = False) -> None:
        if self._map is None:
            return
        now = self._clock()
        if not force and now - self._last_save < _MAP_SAVE_INTERVAL_S:
            return
        self._last_save = now
        payload = {
            "version": MAP_VERSION,
            "tool": "lumina",
            "source": self.source,
            "image": str(self.image_path),
            "size": self._map.size,
            "sector_size": self.sector_size,
            "phase": self._phase,
            "position": self._position,
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "ranges": self._map.to_list(),
        }
        tmp = self.map_path.with_name(self.map_path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            give_to_user(tmp)
            os.replace(tmp, self.map_path)
        except OSError as exc:
            _log.error("Cannot save imaging map %s: %s", self.map_path, exc)

    def _tick(self, progress_cb: _ProgressCb) -> None:
        self._save_map()
        self._emit(progress_cb)

    def _emit(self, progress_cb: _ProgressCb, *, force: bool = False) -> None:
        if progress_cb is None or self._map is None:
            return
        now = self._clock()
        if not force and now - self._last_progress < _PROGRESS_INTERVAL_S:
            return
        self._last_progress = now
        progress_cb(self.snapshot(fresh=force))

    def snapshot(self, *, fresh: bool = False) -> ImagingProgress:
        assert self._map is not None
        elapsed = max(0.0, self._clock() - self._started)
        rescued = self._map.total(FINISHED)
        rate = (rescued - self._rescued_at_start) / elapsed if elapsed > 0 else 0.0
        return ImagingProgress(
            phase=self._phase,
            position=self._position,
            size=self._map.size,
            rescued=rescued,
            bad=self._map.total(BAD),
            non_tried=self._map.total(NON_TRIED),
            non_trimmed=self._map.total(NON_TRIMMED),
            read_errors=self._read_errors,
            rate_bps=rate,
            elapsed_s=elapsed,
            media_files=self._media_files,
            media_bytes=self._media_bytes,
            media_saved=self._media_saved(fresh),
        )

    def _result(self, stopped: bool) -> ImagingResult:
        assert self._map is not None
        pending = self._map.total(NON_TRIED) + self._map.total(NON_TRIMMED)
        return ImagingResult(
            completed=not stopped and pending == 0,
            stopped=stopped,
            size=self._map.size,
            rescued=self._map.total(FINISHED),
            bad=self._map.total(BAD),
            read_errors=self._read_errors,
            elapsed_s=max(0.0, self._clock() - self._started),
            image_path=str(self.image_path),
            map_path=str(self.map_path),
            bad_ranges=list(self._map.iter_status(BAD)),
        )
