"""
Tests for HFSPlusParser in app/core/fs_parser.py

Uses tempfile.mkstemp() to create real binary files — no PyQt6.
"""
from __future__ import annotations

import os
import struct
import tempfile
from unittest.mock import patch

from app.core.extraction import iter_file_bytes, plan_reads
from app.core.fs_parser import HFSPlusParser, detect_fs
from tests import hfsplus_builder as hfs

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_VH_OFFSET = 1024
_HFSPLUS_SIG = 0x482B
_HFSX_SIG = 0x4858


def make_hfsplus_volume_header(
    *,
    signature: int = _HFSPLUS_SIG,
    block_size: int = 4096,
    total_blocks: int = 500000,
) -> bytes:
    """
    Build a 162-byte HFS+ Volume Header (Big-Endian).
    Only the fields checked by probe() are set.
    """
    vh = bytearray(162)
    # Signature at offset 0 (BE u16)
    struct.pack_into(">H", vh, 0, signature)
    # blockSize at offset 40 (BE u32)
    struct.pack_into(">I", vh, 40, block_size)
    # totalBlocks at offset 44 (BE u32)
    struct.pack_into(">I", vh, 44, total_blocks)
    return bytes(vh)


def make_hfsplus_image(
    signature: int = _HFSPLUS_SIG,
    block_size: int = 4096,
    total_blocks: int = 500000,
    total_size: int = 4096,
) -> bytes:
    """Build a minimal HFS+ image: 1024 bytes padding + Volume Header."""
    vh = make_hfsplus_volume_header(
        signature=signature,
        block_size=block_size,
        total_blocks=total_blocks,
    )
    buf = bytearray(max(total_size, _VH_OFFSET + len(vh)))
    buf[_VH_OFFSET:_VH_OFFSET + len(vh)] = vh
    return bytes(buf)


def _write_tmp(data: bytes) -> tuple[int, str]:
    fd, path = tempfile.mkstemp(suffix=".img")
    try:
        os.write(fd, data)
        os.lseek(fd, 0, os.SEEK_SET)
    except Exception:
        os.close(fd)
        os.unlink(path)
        raise
    return fd, path


def _no_stop() -> bool:
    return False


def _no_progress(pct: int) -> None:
    pass


# ---------------------------------------------------------------------------
# Test: probe()
# ---------------------------------------------------------------------------

class TestHFSPlusProbe:
    def test_probe_valid_hfsplus(self):
        data = make_hfsplus_image(signature=_HFSPLUS_SIG)
        fd, path = _write_tmp(data)
        try:
            parser = HFSPlusParser("test.img", fd)
            assert parser.probe() is True
        finally:
            os.close(fd)
            os.unlink(path)

    def test_probe_valid_hfsx(self):
        data = make_hfsplus_image(signature=_HFSX_SIG)
        fd, path = _write_tmp(data)
        try:
            parser = HFSPlusParser("test.img", fd)
            assert parser.probe() is True
        finally:
            os.close(fd)
            os.unlink(path)

    def test_probe_rejects_ntfs(self):
        data = bytearray(4096)
        data[3:11] = b"NTFS    "
        fd, path = _write_tmp(bytes(data))
        try:
            parser = HFSPlusParser("test.img", fd)
            assert parser.probe() is False
        finally:
            os.close(fd)
            os.unlink(path)

    def test_probe_rejects_fat32(self):
        # FAT32 has its signature at a different location — no HFS+ magic
        data = bytearray(4096)
        data[0x52:0x5A] = b"FAT32   "
        data[0x0B:0x0D] = struct.pack("<H", 512)  # bytes_per_sector
        fd, path = _write_tmp(bytes(data))
        try:
            parser = HFSPlusParser("test.img", fd)
            assert parser.probe() is False
        finally:
            os.close(fd)
            os.unlink(path)

    def test_probe_rejects_wrong_signature(self):
        data = make_hfsplus_image(signature=0xDEAD)
        fd, path = _write_tmp(data)
        try:
            parser = HFSPlusParser("test.img", fd)
            assert parser.probe() is False
        finally:
            os.close(fd)
            os.unlink(path)

    def test_probe_rejects_too_short(self):
        # Less than 1024 + 162 bytes
        data = b"\x00" * 512
        fd, path = _write_tmp(data)
        try:
            parser = HFSPlusParser("test.img", fd)
            assert parser.probe() is False
        finally:
            os.close(fd)
            os.unlink(path)

    def test_probe_rejects_zero_block_size(self):
        data = make_hfsplus_image(block_size=0)
        fd, path = _write_tmp(data)
        try:
            parser = HFSPlusParser("test.img", fd)
            assert parser.probe() is False
        finally:
            os.close(fd)
            os.unlink(path)

    def test_probe_big_endian_parsing(self):
        """Verify that probe() correctly uses Big-Endian byte order."""
        # Build Volume Header manually in Big-Endian
        vh = bytearray(162)
        # Signature "H+" = 0x482B in BE → bytes 0x48, 0x2B
        vh[0] = 0x48
        vh[1] = 0x2B
        # blockSize = 8192 = 0x00002000 in BE at offset 40
        vh[40] = 0x00
        vh[41] = 0x00
        vh[42] = 0x20
        vh[43] = 0x00
        # totalBlocks = 1000 = 0x000003E8 in BE at offset 44
        vh[44] = 0x00
        vh[45] = 0x00
        vh[46] = 0x03
        vh[47] = 0xE8

        buf = bytearray(max(4096, _VH_OFFSET + 162))
        buf[_VH_OFFSET:_VH_OFFSET + 162] = vh
        fd, path = _write_tmp(bytes(buf))
        try:
            parser = HFSPlusParser("test.img", fd)
            assert parser.probe() is True
            assert parser._block_size == 8192
            assert parser._total_blocks == 1000
        finally:
            os.close(fd)
            os.unlink(path)

    def test_probe_swallows_exceptions(self):
        """OSError from read → False, no exception propagates."""
        with patch("app.core.fs_parser.os.lseek", side_effect=OSError("I/O error")):
            parser = HFSPlusParser("test.img", 99)
            result = parser.probe()
        assert result is False

    def test_probe_rejects_non_power_of_two_block_size(self):
        """Block size must be a power of 2."""
        data = make_hfsplus_image(block_size=3000)
        fd, path = _write_tmp(data)
        try:
            parser = HFSPlusParser("test.img", fd)
            assert parser.probe() is False
        finally:
            os.close(fd)
            os.unlink(path)


# ---------------------------------------------------------------------------
# Test: enumerate_files()
# ---------------------------------------------------------------------------

class TestHFSPlusEnumerateFiles:
    def test_enumerate_returns_zero_on_unprobed(self):
        """If the volume is not HFS+, enumerate returns 0."""
        data = b"\x00" * 4096
        fd, path = _write_tmp(data)
        try:
            parser = HFSPlusParser("test.img", fd)
            count = parser.enumerate_files(
                stop_flag=_no_stop,
                progress_cb=_no_progress,
                file_found_cb=lambda info: None,
            )
            assert count == 0
        finally:
            os.close(fd)
            os.unlink(path)

    def test_enumerate_calls_progress_cb(self):
        """progress_cb(100) must always be called."""
        data = make_hfsplus_image()
        fd, path = _write_tmp(data)
        try:
            progress_calls: list[int] = []
            parser = HFSPlusParser("test.img", fd)
            parser.enumerate_files(
                stop_flag=_no_stop,
                progress_cb=lambda pct: progress_calls.append(pct),
                file_found_cb=lambda info: None,
            )
            assert 100 in progress_calls
        finally:
            os.close(fd)
            os.unlink(path)


# ---------------------------------------------------------------------------
# Test: detect_fs() integration
# ---------------------------------------------------------------------------

class TestHFSPlusDetectFS:
    def test_detect_fs_returns_hfsplus(self):
        """detect_fs() should return HFSPlusParser for an HFS+ image."""
        data = make_hfsplus_image()
        fd, path = _write_tmp(data)
        try:
            parser = detect_fs("test.img", fd)
            assert parser is not None
            assert isinstance(parser, HFSPlusParser)
        finally:
            os.close(fd)
            os.unlink(path)


# ---------------------------------------------------------------------------
# Test: files of a whole volume
# ---------------------------------------------------------------------------

BLOCK = hfs.BLOCK


def _jpeg(blocks: int, size: int, seed: int) -> bytes:
    body = b"".join(bytes([seed, n]) * (BLOCK // 2) for n in range(blocks))
    return (b"\xff\xd8\xff\xe0" + body)[:size]


def _files(volume: hfs.Volume) -> dict[str, tuple[dict, bytes]]:
    fd, path = _write_tmp(volume.build())
    found: dict[str, tuple[dict, bytes]] = {}
    try:
        parser = detect_fs(path, fd)
        assert isinstance(parser, HFSPlusParser)

        def add(info: dict) -> None:
            found[info["mft_path"]] = (
                info,
                b"".join(iter_file_bytes(fd, plan_reads(info)[0]))[: info["size_bytes"]],
            )

        assert parser.enumerate_files(_no_stop, _no_progress, add) == len(found)
    finally:
        os.close(fd)
        os.unlink(path)
    return found


class TestHFSPlusFiles:
    def test_names_folders_sizes_and_contents(self):
        photo = _jpeg(3, 9000, 1)
        note = b"bonjour"
        leaves = [
            hfs.node(
                [
                    hfs.folder(1, "Essai", hfs.ROOT),
                    hfs.folder(hfs.ROOT, "Noe\u0308l", 20),
                    hfs.file(hfs.ROOT, ".journal", 16, 100, [(3, 1)]),
                    hfs.file(hfs.ROOT, "raccourci", 17, 5, [(110, 1)], mode=0o120755),
                    hfs.file(hfs.ROOT, "vide.txt", 18, 0, []),
                ],
                following=2,
            ),
            hfs.node(
                [
                    hfs.file(20, "photo.jpg", 21, len(photo), [(100, 2), (105, 1)]),
                    hfs.file(20, "a:b.txt", 22, len(note), [(110, 1)]),
                ]
            ),
        ]
        contents = {100: photo[: 2 * BLOCK], 105: photo[2 * BLOCK :], 110: note}
        for split in (False, True):
            found = _files(hfs.Volume(leaves, contents=contents, split_catalog=split))
            assert set(found) == {"/Noël/photo.jpg", "/Noël/a_b.txt"}
            info, data = found["/Noël/photo.jpg"]
            assert data == photo
            assert info["integrity"] == 95
            assert info["modified"].startswith(("2019-12-31", "2020-01-0"))
            assert len(info["data_runs"]) == 2
            assert found["/Noël/a_b.txt"][1] == note

    def test_more_than_eight_pieces(self):
        photo = _jpeg(10, 10 * BLOCK, 2)
        extents = [(100 + 2 * n, 1) for n in range(10)]
        contents = {start: photo[n * BLOCK :][:BLOCK] for n, (start, _c) in enumerate(extents)}
        record = bytearray(hfs.file(hfs.ROOT, "p.jpg", 21, len(photo), extents))
        more = struct.pack(">HBBII", 10, 0, 0, 21, 8)
        more += b"".join(struct.pack(">II", *e) for e in extents[8:]).ljust(64, b"\0")
        leaves = [hfs.node([bytes(record)])]
        info, data = _files(hfs.Volume(leaves, overflow=[more], contents=contents))["/p.jpg"]
        assert data == photo and info["integrity"] == 95
        info, _data = _files(hfs.Volume(leaves, contents=contents))["/p.jpg"]
        assert info["integrity"] == 40

    def test_hard_link_keeps_its_name(self):
        private = "\0\0\0\0HFS+ Private Data"
        leaves = [
            hfs.node(
                [
                    hfs.folder(hfs.ROOT, private, 19),
                    hfs.file(19, "iNode21", 21, 7, [(100, 1)]),
                    hfs.file(hfs.ROOT, "lien.txt", 30, 0, [], link=21),
                ]
            )
        ]
        found = _files(hfs.Volume(leaves, contents={100: b"bonjour"}))
        assert {name: data for name, (_info, data) in found.items()} == {"/lien.txt": b"bonjour"}


class TestHFSPlusDeleted:
    LIVE = hfs.node(
        [hfs.folder(hfs.ROOT, "Vacances", 20), hfs.file(20, "reste.txt", 21, 7, [(90, 1)])]
    )

    def _volume(self, **options) -> hfs.Volume:
        photo = _jpeg(2, 6000, 3)
        contents = {90: b"bonjour", 100: photo, **options.pop("contents", {})}
        return hfs.Volume([self.LIVE], contents=contents, freed=[(100, 10)], **options)

    def test_from_the_journal(self):
        old = hfs.file(20, "photo.jpg", 22, 6000, [(100, 2)])
        emptied = hfs.file(20, "photo.jpg", 22, 0, [])
        journal = (b"\0" * 700 + old + b"xyz" + emptied + hfs.file(20, "reste.txt", 21, 7, [(90, 1)]))
        found = _files(self._volume(journal=journal))
        assert set(found) == {"/Vacances/reste.txt", "/Vacances/photo.jpg"}
        info, data = found["/Vacances/photo.jpg"]
        assert data == _jpeg(2, 6000, 3)
        assert info["deleted"] is True and info["integrity"] == 85
        assert "deleted" not in found["/Vacances/reste.txt"][0]

    def test_from_a_node_out_of_use(self):
        old = hfs.node(
            [
                hfs.folder(hfs.ROOT, "Ancien", 40),
                hfs.file(40, "photo.jpg", 41, 6000, [(100, 2)]),
            ]
        )
        found = _files(self._volume(old_nodes=[old]))
        assert found["/Ancien/photo.jpg"][0]["integrity"] == 85

    def test_contents_gone_or_partly_reused(self):
        old = hfs.file(20, "photo.jpg", 22, 6000, [(100, 2)])
        assert set(_files(self._volume(journal=old, contents={100: b"autre chose"}))) == {
            "/Vacances/reste.txt"
        }
        partly = hfs.file(20, "photo.jpg", 22, 11 * BLOCK, [(100, 11)])  # block 110 is in use
        assert _files(self._volume(journal=partly))["/Vacances/photo.jpg"][0]["integrity"] == 40

    def test_damaged_metadata_never_raises(self):
        image = bytearray(self._volume(journal=b"\0\x02" * 2000).build())
        for at in range(8 * BLOCK, 10 * BLOCK, 7):
            image[at] ^= 0x5A
        fd, path = _write_tmp(bytes(image))
        try:
            HFSPlusParser(path, fd).enumerate_files(_no_stop, _no_progress, lambda info: None)
        finally:
            os.close(fd)
            os.unlink(path)
