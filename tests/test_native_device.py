"""Physical disks with the Rust engine: reading a damaged disk, and the scan."""

from __future__ import annotations

import errno
import io
import random
import sys
import textwrap
import threading
import time

import pytest

from app.core.file_carver import ClaimSet, FileCarver
from app.core.imaging import DeviceStalledError
from app.core.native import device as device_mod
from app.core.native.client import NativeScanClient, NativeUnavailableError
from app.core.native.device import DeviceLostError, DeviceReader
from app.core.native.stream import NativeStreamError, carve_device

KB, MB = 1024, 1024 * 1024
HELPER = NativeScanClient(engine="native")
needs_helper = pytest.mark.skipif(not HELPER.available(), reason="Rust helper not built")


class FakeDisk:
    """Behaves like a raw device: aligned reads only, errors on bad ranges."""

    def __init__(self, data: bytes, bad=(), gone_after: int | None = None) -> None:
        self.data = data
        self.size = len(data)
        self.bad = list(bad)
        self.reads: list[tuple[int, int]] = []
        self.gone_after = gone_after
        self.delay = 0.0

    def read_at(self, offset: int, length: int) -> bytes:
        assert offset % 4096 == 0, "unaligned offset"
        assert length % 4096 == 0 or offset + length == self.size, "unaligned length"
        assert offset + length <= self.size, "read past the end"
        self.reads.append((offset, length))
        if self.delay:
            time.sleep(self.delay)
        if self.gone_after is not None and offset + length > self.gone_after:
            raise OSError(errno.ENODEV, "gone")
        for a, b in self.bad:
            if offset < b and offset + length > a:
                raise OSError(errno.EIO, "bad sector")
        return self.data[offset : offset + length]

    def close(self) -> None:
        pass


@pytest.fixture
def disk_of(monkeypatch):
    def make(data: bytes, **kw) -> tuple[FakeDisk, DeviceReader]:
        disk = FakeDisk(data, **kw)
        monkeypatch.setattr(
            device_mod, "device_size", lambda _p: 0 if disk.gone_after is not None else disk.size
        )
        return disk, DeviceReader("disk", disk.size, open_source=lambda _p, _s: disk, timeout_s=5)

    return make


def never() -> bool:
    return False


# ── DeviceReader ─────────────────────────────────────────────────────────────


def test_reads_are_aligned_and_stop_at_the_end(disk_of):
    data = random.Random(1).randbytes(MB + 1536)  # 512-byte sectors, odd size
    _disk, reader = disk_of(data)
    assert reader.read_at(5, 10) == data[5:15]
    assert reader.read_at(MB + 1500, 100) == data[MB + 1500 :]
    assert reader.read_at(len(data), 1) == b""
    assert reader.read_block(MB, MB, never) == data[MB:]


def test_a_bad_sector_costs_64_kb_not_the_block(disk_of):
    data = random.Random(2).randbytes(4 * MB)
    _disk, reader = disk_of(data, bad=[(MB + 100, MB + 200)])
    block = reader.read_block(0, 4 * MB, never)
    assert len(block) == 4 * MB
    assert block[:MB] == data[:MB]
    assert block[MB : MB + 64 * KB] == bytes(64 * KB)
    assert block[MB + 64 * KB :] == data[MB + 64 * KB :]
    assert (reader.bad_zones, reader.bad_bytes) == (1, 64 * KB)


def test_a_dead_zone_is_crossed_in_few_reads(disk_of):
    data = random.Random(3).randbytes(48 * MB)
    disk, reader = disk_of(data, bad=[(5 * MB, 40 * MB)])
    out = b"".join(reader.read_block(p, 4 * MB, never) for p in range(0, 48 * MB, 4 * MB))
    assert out[:5 * MB] == data[: 5 * MB]
    assert out[42 * MB :] == data[42 * MB :]
    assert reader.bad_zones == 1
    failed = [r for r in disk.reads if r[0] < 40 * MB and r[0] + r[1] > 5 * MB]
    assert len(failed) < 50  # 35 MB in 64 KB steps would be 560 slow reads


def test_unplugged_disk_is_reported(disk_of):
    _disk, reader = disk_of(bytes(4 * MB), gone_after=2 * MB)
    with pytest.raises(DeviceLostError):
        reader.read_block(0, 4 * MB, never)


def test_silent_disk_is_reported_and_not_asked_again():
    release = threading.Event()

    class Stuck(FakeDisk):
        def read_at(self, offset, length):
            release.wait(10)
            return super().read_at(offset, length)

    reader = DeviceReader(
        "disk", MB, open_source=lambda _p, _s: Stuck(bytes(MB)), timeout_s=0.2
    )
    with pytest.raises(DeviceStalledError):
        reader.read_block(0, MB, never)
    assert reader.stalled
    assert reader.read_at(0, 10) == b""
    release.set()


def test_hidden_end_of_a_windows_volume_is_not_damage(disk_of):
    data = random.Random(4).randbytes(2 * MB)

    class Volume(FakeDisk):
        def read_at(self, offset, length):
            if offset + length > 2 * MB - 4096:
                exc = OSError(errno.EINVAL, "sector not found")
                exc.winerror = 27
                raise exc
            return super().read_at(offset, length)

    reader = DeviceReader("disk", 2 * MB, open_source=lambda _p, _s: Volume(data))
    block = reader.read_block(0, 2 * MB, never)
    assert block[: 2 * MB - 64 * KB] == data[: 2 * MB - 64 * KB]
    assert reader.bad_zones == 0


# ── The scan ─────────────────────────────────────────────────────────────────


def _photo(seed: int) -> bytes:
    image = pytest.importorskip("PIL.Image")
    raw = random.Random(seed).randbytes(80 * 60 * 3)
    buf = io.BytesIO()
    image.frombytes("RGB", (80, 60), raw).resize((900, 675)).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _disk_with_photos(size: int, offsets: list[int]) -> tuple[bytes, list[tuple[int, int]]]:
    data = bytearray(random.Random(9).randbytes(64 * KB) * (size // (64 * KB)))
    placed = []
    for n, offset in enumerate(offsets):
        photo = _photo(n)
        data[offset : offset + len(photo)] = photo
        placed.append((offset, len(photo)))
    return bytes(data), placed


def _photos(files: list[dict]) -> list[tuple[int, int]]:
    return sorted((f["offset"], f["size_bytes"]) for f in files if f["type"] == "JPG")


@needs_helper
def test_same_files_as_the_python_engine(tmp_path):
    # Photos across block limits: header, body and end in different blocks.
    offsets = [4096, MB - 2, 2 * MB - 60 * KB, 5 * MB + 512, 7 * MB + 10 * KB]
    data, placed = _disk_with_photos(9 * MB + 1536 // 1536 * 64 * KB, offsets)
    image = tmp_path / "disk.img"
    image.write_bytes(data)
    native: list[dict] = []
    percents: list[int] = []
    summary = carve_device(
        str(image), FileCarver(), on_file=native.append, on_progress=percents.append, block_size=MB
    )
    python = FileCarver().scan(str(image))

    def key(files):
        return sorted((f["offset"], f["type"], f["size_kb"], f["integrity"]) for f in files)

    assert _photos(native) == placed
    assert key(native) == key(python)
    assert summary.end == "done"
    assert summary.bytes_scanned == len(data)
    assert percents == sorted(percents)
    assert percents[-1] == 100


@needs_helper
def test_disk_is_read_once_and_in_order(disk_of):
    data, placed = _disk_with_photos(16 * MB, [MB, 6 * MB - 100, 12 * MB])
    disk, reader = disk_of(data)
    files: list[dict] = []
    carve_device("disk", FileCarver(), on_file=files.append, reader=reader, block_size=MB)
    assert _photos(files) == placed
    assert [r[0] for r in disk.reads] == list(range(0, 16 * MB, MB))


@needs_helper
def test_photos_around_a_bad_zone_are_found(disk_of):
    data, placed = _disk_with_photos(12 * MB, [MB, 9 * MB])
    _disk, reader = disk_of(data, bad=[(4 * MB, 6 * MB)])
    files: list[dict] = []
    summary = carve_device("disk", FileCarver(), on_file=files.append, reader=reader)
    assert _photos(files) == placed
    assert summary.end == "done"
    assert summary.bad_zones == 1
    assert 2 * MB <= summary.bad_bytes <= 3 * MB


@needs_helper
def test_unplugged_disk_keeps_the_files_found(disk_of):
    data, placed = _disk_with_photos(16 * MB, [MB, 14 * MB])
    _disk, reader = disk_of(data, gone_after=8 * MB)
    files: list[dict] = []
    summary = carve_device("disk", FileCarver(), on_file=files.append, reader=reader, block_size=MB)
    assert summary.end == "lost"
    assert summary.bytes_scanned == 8 * MB
    assert _photos(files) == placed[:1]


@needs_helper
def test_pause_stops_reading_the_disk(disk_of):
    disk, reader = disk_of(bytes(64 * MB))
    disk.delay = 0.01
    paused = threading.Event()
    result: list = []
    thread = threading.Thread(
        target=lambda: result.append(
            carve_device(
                "disk",
                FileCarver(),
                on_file=lambda _f: None,
                reader=reader,
                pause_flag=paused.is_set,
                block_size=MB,
            )
        )
    )
    paused.set()
    thread.start()
    time.sleep(0.6)
    assert len(disk.reads) == 0
    paused.clear()
    thread.join(30)
    assert result[0].end == "done"
    assert len(disk.reads) == 64


@needs_helper
def test_stop_is_quick_even_on_a_slow_disk(disk_of):
    data, placed = _disk_with_photos(32 * MB, [4096])
    disk, reader = disk_of(data)
    disk.delay = 0.05
    files: list[dict] = []
    started = time.monotonic()
    summary = carve_device(
        "disk",
        FileCarver(),
        on_file=files.append,
        reader=reader,
        stop_flag=lambda: bool(files),
        block_size=MB,
    )
    assert summary.end == "stopped"
    assert _photos(files) == placed
    assert time.monotonic() - started < 5


def _dying_helper(tmp_path, blocks: int) -> NativeScanClient:
    """Answers *blocks* blocks (finding JPEG headers), then exits."""
    path = tmp_path / "helper.py"
    path.write_text(
        textwrap.dedent(
            f"""
            import json, sys
            src, out = sys.stdin.buffer, sys.stdout
            sigs = json.loads(src.readline())["signatures"]
            for _ in range({blocks}):
                cmd = json.loads(src.readline())
                data = src.read(cmd["length"])
                items = []
                for s in sigs:
                    if s["ext"] != ".jpg":
                        continue
                    at = data.find(bytes.fromhex(s["header_hex"]))
                    if at >= 0:
                        items.append({{"offset": cmd["offset"] + at,
                                       "signature_id": s["signature_id"], "ext": s["ext"]}})
                rid = cmd["request_id"]
                print(json.dumps({{"event": "candidates", "request_id": rid,
                                   "batch_index": 0, "items": items}}))
                print(json.dumps({{"event": "block_done", "request_id": rid,
                                   "offset": cmd["offset"], "length": cmd["length"],
                                   "candidates": len(items)}}), flush=True)
            """
        ),
        encoding="utf-8",
    )
    return NativeScanClient(helper_command=[sys.executable, "-S", str(path)], engine="native")


def test_python_takes_over_where_the_helper_died(tmp_path):
    data, placed = _disk_with_photos(8 * MB, [MB + 4096, 6 * MB])
    image = tmp_path / "disk.img"
    image.write_bytes(data)
    files: list[dict] = []
    carver, counter, claims = FileCarver(), {}, ClaimSet()
    with pytest.raises(NativeStreamError) as caught:
        carve_device(
            str(image),
            carver,
            on_file=files.append,
            client=_dying_helper(tmp_path, 4),
            block_size=MB,
            counter=counter,
            claims=claims,
        )
    # Block 4 is only checked if block 5 was in memory already.
    assert caught.value.resume_offset in (3 * MB, 4 * MB)
    carver.scan(
        str(image),
        file_found_cb=files.append,
        start_offset=caught.value.resume_offset,
        counter=counter,
        claims=claims,
    )
    assert _photos(files) == placed
    names = [f["name"] for f in files]
    assert len(names) == len(set(names))


def test_missing_helper_is_said_before_touching_the_disk(tmp_path):
    client = NativeScanClient(helper_path=tmp_path / "none", engine="native")
    with pytest.raises(NativeUnavailableError):
        carve_device("does-not-exist", FileCarver(), on_file=lambda _f: None, client=client)


# ── ScanWorker ───────────────────────────────────────────────────────────────


@pytest.fixture
def worker_on(monkeypatch, tmp_path, qapp):
    """A ScanWorker that takes an image file for a physical disk."""
    from app.workers import scan_worker

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scan_worker, "_is_local_image_source", lambda _d: False)
    monkeypatch.setattr("app.core.fs_parser.detect_fs", lambda _raw, _fd: None)

    def make(data: bytes, engine: str = "auto"):
        monkeypatch.setenv("LUMINA_SCAN_ENGINE", engine)
        image = tmp_path / "disk.img"
        image.write_bytes(data)
        worker = scan_worker.ScanWorker({"device": str(image), "scan_mode": "deep"})
        worker.seen, worker.errors = [], []
        worker.files_batch_found.connect(worker.seen.extend)
        worker.error.connect(worker.errors.append)
        return worker

    return make


@needs_helper
def test_worker_uses_rust_on_a_physical_disk(worker_on):
    data, placed = _disk_with_photos(6 * MB, [MB, 4 * MB])
    worker = worker_on(data, "native")
    worker.run()
    assert _photos(worker.seen) == placed
    assert {f["source"] for f in worker.seen} == {"native_carver"}
    assert not worker.errors


def test_worker_falls_back_to_python_without_the_helper(worker_on, monkeypatch, tmp_path):
    monkeypatch.setattr(NativeScanClient, "helper_path", lambda _self: tmp_path / "none")
    data, placed = _disk_with_photos(4 * MB, [MB])
    worker = worker_on(data)
    worker.run()
    assert _photos(worker.seen) == placed
    assert {f["source"] for f in worker.seen} == {"carver"}


@needs_helper
def test_worker_keeps_files_when_the_disk_is_unplugged(worker_on, monkeypatch, disk_of):
    data, placed = _disk_with_photos(16 * MB, [MB, 14 * MB])
    worker = worker_on(data)
    _disk, reader = disk_of(data, gone_after=8 * MB)
    monkeypatch.setattr("app.core.native.stream.DeviceReader", lambda *_a, **_k: reader)
    done: list = []
    worker.finished.connect(done.extend)
    worker.run()
    assert _photos(done) == placed[:1]
    assert len(worker.errors) == 1
    assert "débranché" in worker.errors[0]
