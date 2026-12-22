"""APFS: files, snapshots, deleted files and damaged containers."""

from __future__ import annotations

import hashlib
import os
import random
import struct
import zlib
from datetime import datetime

import pytest

from app.core.apfs import HOLE, ApfsContainer
from app.core.apple_compression import CompressionError, lzfse_decode
from app.core.extraction import iter_recovered, plan_reads
from app.core.fs_parser import APFSParser, VolumeSet, detect_fs
from tests.apfs_builder import BS, MTIME, PRIVATE, ApfsImage

JPEG = b"\xff\xd8\xff\xe0"
RNG = random.Random(5)


def jpeg(size: int) -> bytes:
    return JPEG + RNG.randbytes(size - 4)


def never() -> bool:
    return False


class Scan:
    """What Lumina finds on an image, and the bytes it would write out."""

    def __init__(self, image: bytes, tmp_path) -> None:
        path = tmp_path / "disk.img"
        path.write_bytes(image)
        self.path = str(path)
        self.files: list[dict] = []
        self.percents: list[int] = []
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            self.parser = detect_fs(str(path), fd)
            assert self.parser is not None
            self.count = self.parser.enumerate_files(never, self.percents.append, self.files.append)
            self.contents = [b"".join(iter_recovered(fd, f)) for f in self.files]
        finally:
            os.close(fd)
        assert self.count == len(self.files)
        assert self.percents == sorted(self.percents)
        assert self.percents[-1] == 100
        for info, data in zip(self.files, self.contents, strict=True):
            assert len(data) == info["size_bytes"]
            assert info["device"] == str(path)

    def one(self, path: str) -> tuple[dict, bytes]:
        found = [
            (f, d) for f, d in zip(self.files, self.contents, strict=True) if f["mft_path"] == path
        ]
        assert len(found) == 1, (path, [f["mft_path"] for f in self.files])
        return found[0]

    @property
    def paths(self) -> list[str]:
        return sorted(f["mft_path"] for f in self.files)


# ── Detection ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "head",
    [
        b"",
        bytes(4096),
        bytes(32) + b"NXSB",
        (bytes(32) + b"NXSB" + struct.pack("<IQ", 512, 100)).ljust(4096, b"\0"),
        (bytes(32) + b"NXSB" + struct.pack("<IQ", 5000, 100)).ljust(4096, b"\0"),
        (bytes(32) + b"NXSB" + struct.pack("<IQ", 4096, 0)).ljust(4096, b"\0"),
        (bytes(32) + b"APSB" + struct.pack("<IQ", 4096, 100)).ljust(4096, b"\0"),
    ],
)
def test_not_apfs(head, tmp_path):
    path = tmp_path / "x"
    path.write_bytes(head)
    with open(path, "rb") as fh:
        parser = APFSParser("x", fh.fileno())
        percents: list[int] = []
        assert parser.probe() is False
        assert parser.enumerate_files(never, percents.append, lambda _f: None) == 0
        assert percents == [100]


def test_unreadable_disk_is_not_apfs():
    def broken(_offset, _length):
        raise OSError("dead")

    parser = APFSParser("x", -1)
    parser._read_raw = broken
    assert parser.probe() is False


# ── Live files ───────────────────────────────────────────────────────────────


def test_a_large_tree_is_read_whole(tmp_path):
    image = ApfsImage()
    volume = image.volume("Macintosh HD")
    expected = {}
    for d in range(12):
        folder = image.folder(volume, f"Dossier {d}")
        inner = image.folder(volume, "Été à la mer", folder)
        for n in range(60):
            data = RNG.randbytes(RNG.randint(1, 3 * BS))
            image.file(volume, f"photo {n}.jpg", data, inner)
            expected[f"/Dossier {d}/Été à la mer/photo {n}.jpg"] = data
    image.commit()
    assert len(image.leaf_blocks) > 30  # three levels of nodes
    scan = Scan(image.data, tmp_path)
    assert {f["mft_path"]: d for f, d in zip(scan.files, scan.contents, strict=True)} == expected
    info = scan.files[0]
    assert info["fs"] == "APFS"
    assert info["source"] == "apfs"
    assert info["type"] == "JPG"
    assert info["integrity"] == 95
    assert info["modified"] == datetime.fromtimestamp(MTIME // 10**9).isoformat()
    assert not any(f.get("deleted") for f in scan.files)
    assert scan.parser.notes == []


def test_fragmented_sparse_and_cloned_files(tmp_path):
    image = ApfsImage()
    volume = image.volume("Disque")
    data = RNG.randbytes(10 * BS + 77)
    ino = image.file(volume, "morceaux.bin", data, pieces=4)
    clone = image.file(volume, "copie.bin", stream=ino)
    volume.nodes[clone].size = len(data)
    a, b = image.store(b"A" * BS), image.store(b"B" * BS)
    sparse = image.file(volume, "creux.img")
    volume.nodes[sparse].size = 9 * BS + 5
    volume.nodes[sparse].extents = [(0, BS, a), (BS, 3 * BS, 0), (4 * BS, BS, b)]
    image.commit()
    scan = Scan(image.data, tmp_path)
    info, got = scan.one("/morceaux.bin")
    assert got == data
    assert len(info["data_runs"]) == 4
    assert scan.one("/copie.bin")[1] == data
    info, got = scan.one("/creux.img")
    assert got == b"A" * BS + bytes(3 * BS) + b"B" * BS + bytes(4 * BS + 5)
    assert (HOLE, 3 * BS) in info["data_runs"]
    assert info["integrity"] == 95


def test_name_from_the_folder_entry(tmp_path):
    image = ApfsImage()
    volume = image.volume("Disque", hashed=False)
    folder = image.folder(volume, "Lettres")
    image.file(volume, "à Léa.txt", b"bonjour", folder, named=False)
    image.commit()
    assert Scan(image.data, tmp_path).paths == ["/Lettres/à Léa.txt"]


def test_decomposed_names_come_out_composed(tmp_path):
    image = ApfsImage()
    image.file(image.volume("Disque"), "Noe\u0308l.jpg", jpeg(100))
    image.commit()
    assert Scan(image.data, tmp_path).files[0]["name"] == "No\u00ebl.jpg"


def test_several_volumes_without_the_macos_ones(tmp_path):
    image = ApfsImage()
    for name, role in (("System", 1), ("Data", 0x40), ("Preboot", 0x10), ("Photos", 0)):
        image.file(image.volume(name, role=role), "f.txt", name.encode())
    image.commit()
    scan = Scan(image.data, tmp_path)
    assert scan.paths == ["/Data/f.txt", "/Photos/f.txt"]
    assert scan.one("/Data/f.txt")[1] == b"Data"


def test_encrypted_volume_is_reported_not_guessed(tmp_path):
    image = ApfsImage()
    image.file(image.volume("Secret", encrypted=True), "f.txt", b"x")
    image.commit()
    scan = Scan(image.data, tmp_path)
    assert scan.files == []
    assert len(scan.parser.notes) == 1
    assert "« Secret » est chiffré" in scan.parser.notes[0]


def test_icloud_only_files_are_counted(tmp_path):
    image = ApfsImage()
    volume = image.volume("Disque")
    ino = image.file(volume, "nuage.mov", flags=0x40000000)
    volume.nodes[ino].size = 5000
    image.commit()
    scan = Scan(image.data, tmp_path)
    assert scan.files == []
    assert "1 fichier(s) ne sont que dans iCloud" in scan.parser.notes[0]


# ── Compressed files ─────────────────────────────────────────────────────────

TEXT = b"Compressed by macOS, and read back by Lumina. " * 40
# TEXT encoded by Apple's own lzfse tool, and its LZVN payload.
LZFSE_TEXT = bytes.fromhex(
    "6276786e3007000048000000e00c436f6d70726573736564206279206d61634f532c20616e64207265610013c81861636be84c756d696e612e20382ef0fff0fff0fff0fff0fff0fff08de120060000000000000062767824"
)
LZVN_TEXT = bytes.fromhex(
    "e00c436f6d70726573736564206279206d61634f532c20616e64207265610013c81861636be84c756d696e612e20382ef0fff0fff0fff0fff0fff0fff08de1200600000000000000"
)


# bytes(i * i % 251 % 7 + 65 for i in range(4200)), in a "bvx2" (entropy coded) block.
LZFSE_BLOCK = bytes.fromhex(
    "62767832681000008c00300300130020af5404e85c2a005098000000299c90031f404f0a6c2850caa6c0e1554b4f2850d83fc015f003003c045c01f0035c3d085cfd00000000000000000000001b000000000000000000000000000000e02ff92e5e90c7e4e77841de09000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000040d96831e402431a36aad56e4ce89041ef9a3e61ecd6cc2fc097ce68decb3f70d087255fff292c3a0d76f3b1711b3079ba00000000000000000000703de3c7ff75dc9c61ba12093a6d3ecf925f083654d6f856af23452651a88f472662767824"
)


def test_lzfse_entropy_coded_block():
    data = bytes(i * i % 251 % 7 + 65 for i in range(4200))
    assert lzfse_decode(LZFSE_BLOCK) == data
    for cut in range(0, len(LZFSE_BLOCK), 7):
        with pytest.raises(CompressionError):
            lzfse_decode(LZFSE_BLOCK[:cut])


def _decmpfs(kind: int, size: int, packed: bytes = b"") -> bytes:
    return b"fpmc" + struct.pack("<IQ", kind, size) + packed


def _zlib_fork(data: bytes) -> bytes:
    parts = [zlib.compress(data[i : i + 65536]) for i in range(0, len(data), 65536)]
    parts[-1] = b"\xff" + data[(len(parts) - 1) * 65536 :]  # stored as is
    table, at = struct.pack("<I", len(parts)), 4 + 8 * len(parts)
    for part in parts:
        table += struct.pack("<II", at, len(part))
        at += len(part)
    body = table + b"".join(parts)
    head = struct.pack(">IIII", 256, 256 + 4 + len(body), 4 + len(body), 50).ljust(256, b"\0")
    return head + struct.pack(">I", len(body)) + body + bytes(50)


@pytest.mark.parametrize(
    ("kind", "packed"),
    [
        (3, zlib.compress(TEXT)),
        (3, b"\xff" + TEXT),
        (7, LZVN_TEXT),
        (9, b"\xcc" + TEXT),
        (11, LZFSE_TEXT),
        (11, b"\xff" + TEXT),
    ],
)
def test_file_compressed_in_its_attribute(kind, packed, tmp_path):
    image = ApfsImage()
    attrs = {"com.apple.decmpfs": _decmpfs(kind, len(TEXT), packed)}
    image.file(image.volume("Disque"), "a.txt", flags=0x20, unpacked=len(TEXT), xattrs=attrs)
    image.commit()
    info, data = Scan(image.data, tmp_path).one("/a.txt")
    assert data == TEXT
    assert info["decmpfs"] == kind
    assert plan_reads(info)[1] == len(TEXT)


@pytest.mark.parametrize("kind", [4, 8])
def test_file_compressed_in_its_resource_fork(kind, tmp_path):
    data = TEXT * 100 if kind == 4 else TEXT
    fork = _zlib_fork(data) if kind == 4 else struct.pack("<II", 8, 8 + len(LZVN_TEXT)) + LZVN_TEXT
    image = ApfsImage()
    volume = image.volume("Disque")
    stream = image.file(volume, "fork", fork, pieces=2)
    attrs = {
        "com.apple.decmpfs": _decmpfs(kind, len(data)),
        "com.apple.ResourceFork": (stream, len(fork)),
    }
    image.file(volume, "a.txt", flags=0x20, unpacked=len(data), xattrs=attrs)
    image.commit()
    assert Scan(image.data, tmp_path).one("/a.txt")[1] == data


def test_damaged_compressed_file_is_an_error(tmp_path):
    image = ApfsImage()
    attrs = {"com.apple.decmpfs": _decmpfs(3, len(TEXT), b"\x78\x9cgarbage")}
    image.file(image.volume("Disque"), "a.txt", flags=0x20, xattrs=attrs)
    image.commit()
    with pytest.raises(OSError, match="endommagé"):
        Scan(image.data, tmp_path)


# ── Snapshots and deleted files ──────────────────────────────────────────────


def test_file_kept_by_a_snapshot(tmp_path):
    image = ApfsImage()
    volume = image.volume("Disque")
    folder = image.folder(volume, "Vacances")
    photo = jpeg(9000)
    gone = image.file(volume, "plage.jpg", photo, folder)
    image.file(volume, "reste.txt", b"toujours la")
    image.commit(snapshot="com.apple.TimeMachine.2024-07-01")
    del volume.nodes[gone], volume.nodes[folder]
    image.commit()
    scan = Scan(image.data, tmp_path)
    info, data = scan.one("/Vacances/plage.jpg")
    assert data == photo
    assert info["deleted"] is True
    assert info["snapshot"] == "com.apple.TimeMachine.2024-07-01"
    assert info["integrity"] == 95
    assert len(scan.files) == 2


def test_snapshots_of_a_time_machine_disk_are_not_deletions(tmp_path):
    image = ApfsImage()
    volume = image.volume("Sauvegardes", role=0x180)
    ino = image.file(volume, "a.txt", b"sauvegarde")
    image.commit(snapshot="2024-07-01")
    del volume.nodes[ino]
    image.commit()
    info, _data = Scan(image.data, tmp_path).one("/a.txt")
    assert "deleted" not in info


def _with_deleted(tmp_path, change=lambda image, block: None, name="plage.jpg", data=None):
    """An image with one deleted file, changed by *change* after the deletion."""
    image = ApfsImage()
    volume = image.volume("Disque")
    folder = image.folder(volume, "Vacances")
    data = data or jpeg(3 * BS + 9)
    gone = image.file(volume, name, data, folder)
    block = volume.nodes[gone].extents[0][2]
    image.file(volume, "reste.txt", b"toujours la")
    image.commit()
    del volume.nodes[gone], volume.nodes[folder]
    change(image, block)
    image.commit()
    return Scan(image.data, tmp_path), data


def test_deleted_file_in_a_deleted_folder(tmp_path):
    scan, data = _with_deleted(tmp_path)
    info, got = scan.one("/Vacances/plage.jpg")
    assert got == data
    assert info["deleted"] is True
    assert info["integrity"] == 85
    assert "deleted" not in scan.one("/reste.txt")[0]


def test_deleted_file_of_a_type_without_header(tmp_path):
    scan, _ = _with_deleted(tmp_path, name="notes.txt", data=b"texte")
    assert scan.one("/Vacances/notes.txt")[0]["integrity"] == 70


def test_erased_contents_are_not_offered(tmp_path):
    def trim(image, block):
        image.data[block * BS : (block + 4) * BS] = bytes(4 * BS)

    scan, _ = _with_deleted(tmp_path, trim)
    assert scan.paths == ["/reste.txt"]


def test_reused_blocks_lower_the_integrity(tmp_path):
    def reuse(image, block):
        ino = image.file(image.volumes[0], "nouveau.bin")
        node = image.volumes[0].nodes[ino]
        node.size, node.extents = BS, [(0, BS, block + 2)]

    scan, _ = _with_deleted(tmp_path, reuse)
    assert scan.one("/Vacances/plage.jpg")[0]["integrity"] == 60

    def overwrite(image, block):
        reuse(image, block - 2)
        image.data[block * BS : (block + 1) * BS] = b"autre chose".ljust(BS, b".")

    scan, _ = _with_deleted(tmp_path, overwrite)
    assert scan.one("/Vacances/plage.jpg")[0]["integrity"] == 25


def test_state_before_the_deletion_is_kept(tmp_path):
    """macOS first empties the file and moves it away, then removes it."""
    image = ApfsImage()
    volume = image.volume("Disque")
    data = jpeg(5000)
    ino = image.file(volume, "a.jpg", data)
    image.commit()
    node = volume.nodes[ino]
    node.parent, node.name, node.size, node.extents = PRIVATE, "0x10-dead", 0, []
    image.commit()
    del volume.nodes[ino]
    image.commit()
    info, got = Scan(image.data, tmp_path).one("/a.jpg")
    assert got == data
    assert info["deleted"] is True


def test_newest_version_of_a_deleted_file(tmp_path):
    image = ApfsImage()
    volume = image.volume("Disque")
    ino = image.file(volume, "a.jpg", jpeg(3 * BS))
    image.commit()
    new = jpeg(BS + 50)
    volume.nodes[ino].size = len(new)
    volume.nodes[ino].extents = [(0, 2 * BS, image.store(new))]
    image.commit()
    del volume.nodes[ino]
    image.commit()
    assert Scan(image.data, tmp_path).one("/a.jpg")[1] == new


# ── Damaged containers ───────────────────────────────────────────────────────


def _two_commits() -> tuple[ApfsImage, dict[str, bytes]]:
    image = ApfsImage()
    volume = image.volume("Disque")
    files = {f"/{n}.jpg": jpeg(5000 + n) for n in range(80)}
    for path, data in files.items():
        image.file(volume, path[1:], data)
    image.commit()
    image.commit()
    return image, files


def _check_all(image: ApfsImage, files: dict[str, bytes], tmp_path) -> Scan:
    scan = Scan(image.data, tmp_path)
    got = {f["mft_path"]: d for f, d in zip(scan.files, scan.contents, strict=True)}
    assert got == files
    return scan


def test_first_block_destroyed(tmp_path):
    image, files = _two_commits()
    image.wreck(0)
    _check_all(image, files, tmp_path)


def test_newest_checkpoint_destroyed(tmp_path):
    image, files = _two_commits()
    image.wreck(0)
    image.wreck(image.superblock)
    _check_all(image, files, tmp_path)


def test_object_map_of_the_newest_checkpoint_destroyed(tmp_path):
    image, files = _two_commits()
    image.wreck(image.container_omap)
    _check_all(image, files, tmp_path)


def test_file_tree_partly_destroyed(tmp_path):
    """The previous version of the lost leaf still lists its files."""
    image, files = _two_commits()
    image.wreck(image.leaf_blocks[1])
    scan = _check_all(image, files, tmp_path)
    assert not any(f.get("deleted") for f in scan.files)  # lost, not deleted


def test_no_checkpoint_left(tmp_path):
    image, files = _two_commits()
    for block in range(image.blocks):
        kind, sub = struct.unpack_from("<HxxH", image.data, block * BS + 24)
        if kind == 0xB or sub == 0xB:
            image.wreck(block)
    _check_all(image, files, tmp_path)


def test_random_damage_never_breaks_the_scan():
    image, _files = _two_commits()
    image.volumes[0].nodes.popitem()
    image.commit(snapshot="s")
    del image.volumes[0].nodes[20]
    image.commit()
    used = [b for b in range(image.next_block) if any(image.data[b * BS : b * BS + 64])]
    meta = [b for b in used if image.data[b * BS + 24 : b * BS + 26] < b"\x20"][:200]
    rng = random.Random(3)
    from tests.apfs_builder import fletcher

    for _ in range(60):
        data = bytearray(image.data[: image.next_block * BS])
        for block in rng.sample(meta, 6):
            at = block * BS
            for _ in range(rng.randint(1, 8)):
                data[at + rng.randrange(8, BS if rng.random() < 0.5 else 120)] = rng.randrange(256)
            # Damage that the checksum does not show.
            data[at : at + 8] = struct.pack("<Q", fletcher(bytes(data[at + 8 : at + BS])))
        box = ApfsContainer(lambda o, n, d=data: bytes(d[o : o + n]))
        if box.open():
            box.walk(never, lambda _p: None, lambda _f: None)


def test_bad_sectors_only_cost_their_files():
    image, files = _two_commits()
    bad = image.leaf_blocks[1]

    def read(offset, length):
        if offset <= bad * BS < offset + length:
            raise OSError("bad sector")
        return bytes(image.data[offset : offset + length])

    box, found = ApfsContainer(read), []
    assert box.open()
    box.walk(never, lambda _p: None, found.append, old_nodes=False)
    assert 0 < len(found) < len(files)
    assert box.damaged >= 1


def test_stop_flag():
    image, _files = _two_commits()
    box, found = ApfsContainer(lambda o, n: bytes(image.data[o : o + n])), []
    assert box.open()
    box.walk(lambda: len(found) >= 5, lambda _p: None, found.append)
    assert len(found) == 5


# ── Whole disks, CLI ─────────────────────────────────────────────────────────


def _on_a_disk(image: ApfsImage, start: int = 40) -> bytes:
    mbr = bytearray(512)
    struct.pack_into("<BBBBBBBBII", mbr, 0x1BE, 0, 0, 0, 0, 0xAF, 0, 0, 0, start, image.blocks * 8)
    mbr[510:] = b"\x55\xaa"
    return bytes(mbr).ljust(start * 512, b"\0") + bytes(image.data)


def test_partition_of_a_disk(tmp_path):
    image = ApfsImage()
    volume = image.volume("Disque")
    data = jpeg(7000)
    ino = image.file(volume, "a.jpg", data)
    sparse = image.file(volume, "b.bin", b"x" * BS)
    volume.nodes[sparse].size = 3 * BS
    volume.nodes[sparse].extents.append((BS, 2 * BS, 0))
    image.commit()
    scan = Scan(_on_a_disk(image), tmp_path)
    assert isinstance(scan.parser, VolumeSet)
    info, got = scan.one("/a.jpg")
    assert got == data
    assert info["partition"] == 1
    assert info["offset"] == 40 * 512 + volume.nodes[ino].extents[0][2] * BS
    assert scan.one("/b.bin")[1] == b"x" * BS + bytes(2 * BS)


def test_notes_reach_the_whole_disk(tmp_path):
    image = ApfsImage()
    image.volume("Secret", encrypted=True)
    image.commit()
    assert "chiffré" in Scan(_on_a_disk(image), tmp_path).parser.notes[0]


def test_cli_recovers_with_folders(tmp_path):
    from app.cli.main import _recover_files

    image = ApfsImage()
    volume = image.volume("Disque")
    folder = image.folder(volume, "Vacances")
    data = jpeg(7000)
    image.file(volume, "a.jpg", data, folder)
    attrs = {"com.apple.decmpfs": _decmpfs(11, len(TEXT), LZFSE_TEXT)}
    image.file(volume, "b.txt", flags=0x20, xattrs=attrs)
    image.commit()
    scan = Scan(image.data, tmp_path)
    out = tmp_path / "out"
    done = _recover_files(scan.files, str(out), True, scan.path)
    assert (out / "Vacances" / "a.jpg").read_bytes() == data
    assert (out / "b.txt").read_bytes() == TEXT
    assert {f["sha256"] for f in done} == {hashlib.sha256(d).hexdigest() for d in (data, TEXT)}


def test_worker_reports_what_it_could_not_read(tmp_path, monkeypatch, qapp):
    from app.workers.scan_worker import ScanWorker

    image = ApfsImage(1024)
    data = jpeg(7000)
    image.file(image.volume("Photos"), "a.jpg", data)
    image.volume("Secret", encrypted=True)
    image.commit()
    path = tmp_path / "disk.img"
    path.write_bytes(image.data)
    monkeypatch.chdir(tmp_path)
    worker, notes, files = ScanWorker({"device": str(path), "scan_mode": "quick"}), [], []
    worker.notice.connect(notes.append)
    worker.finished.connect(files.extend)
    worker.run()
    assert [f["name"] for f in files] == ["a.jpg"]
    assert len(notes) == 1
    assert "Secret" in notes[0]


def test_results_screen_shows_the_notes(qapp, monkeypatch):
    from app.ui.screen_results import ResultsScreen

    monkeypatch.setattr(ResultsScreen, "_save_to_history", lambda _self, _files: None)
    screen = ResultsScreen()
    screen.load_results([], ["Volume chiffré", "Volume chiffré"])
    assert screen._notice_lbl.text() == "Volume chiffré"
    assert not screen._notice_lbl.isHidden()
    screen.load_results([])
    assert screen._notice_lbl.isHidden()
