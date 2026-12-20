"""
Classic QuickTime .mov files without `ftyp` (cameras of 1998-2005), and the
MP4 plugin's exact sizing through the source.

Files are larger than the 512 KB scan block, and carry MJPEG frames in their
mdat like the cameras of that time, so a missed claim shows up as stray JPGs.
"""

from __future__ import annotations

import os
import struct

import pytest

from app.core.extraction import iter_file_bytes, plan_reads
from app.core.file_carver import ClaimSet, FileCarver
from app.plugins.carvers.quicktime_plugin import QuickTimePlugin
from tests.test_video_sizing import _jpeg_frame, _pad, _scan


def atom(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + kind + payload


def _index(first_chunk: int, chunks: int) -> bytes:
    mvhd = atom(b"mvhd", bytes(100))
    stco = atom(b"stco", struct.pack(">II", 0, chunks) + struct.pack(">I", first_chunk) * chunks)
    stbl = atom(b"stbl", atom(b"stsd", bytes(16)) + stco)
    trak = atom(b"trak", atom(b"tkhd", bytes(84)) + atom(b"mdia", atom(b"minf", stbl)))
    return atom(b"moov", mvhd + trak)


def _samples(frames: int) -> bytes:
    return b"".join(_jpeg_frame(i, 20_000) for i in range(frames))


def camera_mov(
    frames: int = 100, *, leading: bytes = b"", moov_first: bool = False, bad_index: bool = False
) -> bytes:
    """leading + (mdat, moov) or (moov, mdat); stco points at the samples."""
    samples = _samples(frames)
    if moov_first:
        moov_len = len(_index(0, frames))
        first = len(leading) + moov_len + 8
        moov = _index(first if not bad_index else 10**9, frames)
        return leading + moov + atom(b"mdat", samples)
    first = len(leading) + 8
    moov = _index(first if not bad_index else 10**9, frames)
    return leading + atom(b"mdat", samples) + moov


def _movs(found: list[dict]) -> list[dict]:
    return [f for f in found if f["type"] in ("MOV", "MP4")]


# ── Classic QuickTime ─────────────────────────────────────────────────────────


class TestClassicQuickTime:
    def test_camera_mov_mdat_first(self):
        mov = camera_mov(frames=120)
        assert len(mov) > 4 * 512 * 1024  # several scan blocks
        found = _scan(_pad() + mov + _pad())
        (hit,) = _movs(found)
        assert hit["type"] == "MOV"
        assert hit["offset"] == 4096
        assert hit["size_bytes"] == len(mov)
        assert hit["integrity"] == 100
        assert not [f for f in found if f["type"] == "JPG"], "frames must not be separate photos"

    def test_fast_start_moov_first(self):
        mov = camera_mov(moov_first=True)
        (hit,) = _movs(_scan(_pad() + mov + _pad()))
        assert hit["offset"] == 4096 and hit["size_bytes"] == len(mov)
        assert hit["integrity"] == 100

    def test_quicktime_player_wide_atom(self):
        mov = camera_mov(leading=atom(b"wide", b""))
        (hit,) = _movs(_scan(_pad() + mov + _pad()))
        assert hit["offset"] == 4096 and hit["size_bytes"] == len(mov)

    def test_preview_picture_before_movie(self):
        leading = atom(b"pnot", bytes(12)) + atom(b"PICT", bytes(3000))
        mov = camera_mov(leading=leading)
        (hit,) = _movs(_scan(_pad() + mov + _pad()))
        assert hit["offset"] == 4096 and hit["size_bytes"] == len(mov)

    def test_ftyp_with_unlisted_brand_starts_at_ftyp(self):
        ftyp = atom(b"ftyp", b"CAEP" + bytes(4) + b"CAEPisom")
        mov = camera_mov(leading=ftyp)
        (hit,) = _movs(_scan(_pad() + mov + _pad()))
        assert hit["offset"] == 4096 and hit["size_bytes"] == len(mov)
        assert hit["type"] == "MP4"

    def test_index_pointing_elsewhere_needs_repair(self):
        mov = camera_mov(bad_index=True)
        (hit,) = _movs(_scan(_pad() + mov + _pad()))
        assert hit["integrity"] == 60

    def test_truncated_movie_without_index_is_rejected(self):
        mov = camera_mov()
        cut = mov[: len(mov) // 2]  # index at the end is gone
        assert _movs(_scan(_pad() + cut)) == []

    def test_text_mentioning_atoms_is_not_a_movie(self):
        text = (b"The moov atom and the mdat atom of a wide movie. " * 2000) + bytes(4096)
        assert _movs(_scan(text)) == []

    def test_moov_without_tracks_is_rejected(self):
        bogus = atom(b"mdat", bytes(50_000)) + atom(b"moov", atom(b"mvhd", bytes(100)))
        assert _movs(_scan(_pad() + bogus + _pad())) == []

    @pytest.mark.parametrize("first_moov_first", [False, True])
    def test_two_movies_back_to_back(self, first_moov_first):
        a = camera_mov(frames=30, moov_first=first_moov_first)
        b = camera_mov(frames=40, moov_first=not first_moov_first)
        found = _movs(_scan(_pad() + a + b + _pad()))
        assert [(f["offset"], f["size_bytes"]) for f in found] == [
            (4096, len(a)),
            (4096 + len(a), len(b)),
        ]

    def test_extracted_bytes_match(self, tmp_path):
        mov = camera_mov(frames=60)
        src = tmp_path / "img.bin"
        src.write_bytes(_pad() + mov + _pad())
        (hit,) = _movs(FileCarver().scan(str(src)))
        fd = os.open(src, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            ranges, _keep = plan_reads(hit)
            assert b"".join(iter_file_bytes(fd, ranges)) == mov
        finally:
            os.close(fd)

    def test_size_field_in_previous_window_native_path(self, tmp_path):
        """Native engine: the hit can sit at the very start of its window."""
        mov = camera_mov(frames=30)
        content = _pad() + mov + _pad()
        src = tmp_path / "img.bin"
        src.write_bytes(content)
        carver = FileCarver()
        claims = ClaimSet()
        hit_off = 4096 + 4  # the "mdat" type, after its size field
        with open(src, "rb") as fh:

            def read_at(off: int, n: int) -> bytes:
                fh.seek(off)
                return fh.read(n)

            fh.seek(hit_off)
            window = fh.read(1024 * 1024)
            info, reason = carver.build_file_info_from_candidate(
                signature_id=carver.signature_id(".mov", b"mdat"),
                candidate_offset=hit_off,
                data=window,
                data_base_offset=hit_off,
                device=str(src),
                counter={},
                read_at=read_at,
                claims=claims,
            )
        assert reason is None and info is not None
        assert info["offset"] == 4096 and info["size_bytes"] == len(mov)
        assert claims.contains(4096 + len(mov) - 1)

    def test_validate_mime(self):
        plugin = QuickTimePlugin()
        assert plugin.validate_mime(b"moov\x00\x00\x00\x6cmvhd")
        assert not plugin.validate_mime(b"moov atom of the file")
        assert plugin.validate_mime(atom(b"wide", b"") + b"\x00\x00\x10\x00mdat")
        assert not plugin.validate_mime(atom(b"wide", b"") + b"hello world!")


# ── MP4 (ftyp) through the source ─────────────────────────────────────────────


class TestMp4Measure:
    def _mp4(self, frames: int = 80) -> bytes:
        ftyp = atom(b"ftyp", b"mp42" + bytes(4) + b"isom")
        return camera_mov(frames=frames, leading=ftyp)

    def test_exact_size_and_nothing_reported_inside(self):
        mp4 = self._mp4()
        found = _scan(_pad() + mp4 + _pad())
        assert [(f["type"], f["offset"], f["size_bytes"]) for f in found] == [
            ("MP4", 4096, len(mp4))
        ]
        assert found[0]["integrity"] == 100

    def test_truncated_mp4_is_marked(self):
        mp4 = self._mp4()
        (hit,) = _movs(_scan(_pad() + mp4[: len(mp4) // 2]))
        assert hit["integrity"] == 70

    @pytest.mark.parametrize(("brand", "ftype"), [(b"qt  ", "MOV"), (b"3gp4", "3GP")])
    def test_brand_extension_kept(self, brand, ftype):
        ftyp = atom(b"ftyp", brand + bytes(4) + brand)
        mov = camera_mov(frames=20, leading=ftyp)
        found = _scan(_pad() + mov + _pad())
        assert [(f["type"], f["offset"], f["size_bytes"]) for f in found] == [
            (ftype, 4096, len(mov))
        ]
