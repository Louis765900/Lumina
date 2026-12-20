"""
Exact sizing of video/bitmap containers (AVI/RIFF, ASF, MPEG-PS/ES, BMP)
and suppression of the signatures found *inside* a recovered container.

Synthetic files are deliberately larger than the 512 KB scan block used for
small (< 100 GB) disks, which is where the old 700 MB / 300 MB guesses came
from.
"""

from __future__ import annotations

import os
import struct
import tempfile

import pytest

from app.core.file_carver import ClaimSet, FileCarver, _LookaheadReader
from app.plugins.carvers.asf_plugin import AsfPlugin
from app.plugins.carvers.bmp_plugin import BmpPlugin
from app.plugins.carvers.mpeg_plugin import MpegPlugin, _pack_length
from app.plugins.carvers.riff_plugin import RiffPlugin

# ── Builders ──────────────────────────────────────────────────────────────────


def _chunk(fourcc: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if len(payload) & 1 else b""
    return fourcc + struct.pack("<I", len(payload)) + payload + pad


def _list(kind: bytes, payload: bytes) -> bytes:
    return _chunk(b"LIST", kind + payload)


def _jpeg_frame(n: int, size: int = 20_000) -> bytes:
    def seg(marker: int, payload: bytes) -> bytes:
        return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload

    head = (
        b"\xff\xd8"
        + seg(0xE0, b"AVI1\x00" + bytes(9))
        + seg(0xDB, b"\x00" + bytes(64))
        + seg(0xC0, b"\x08\x00\xf0\x01\x40\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01")
        + seg(0xC4, b"\x00" + bytes(16) + b"\x00")
        + seg(0xDA, b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00")
    )
    body = bytes(((i + n) % 250) + 1 for i in range(size - len(head) - 2))
    return head + body + b"\xff\xd9"


def mjpeg_avi(frames: int = 120, form: bytes = b"AVI ") -> bytes:
    hdrl = _list(b"hdrl", _chunk(b"avih", bytes(56)) + _list(b"strl", _chunk(b"strh", bytes(56))))
    movi = _list(b"movi", b"".join(_chunk(b"00dc", _jpeg_frame(i)) for i in range(frames)))
    idx1 = _chunk(b"idx1", bytes(16 * frames))
    body = form + hdrl + movi + idx1
    return b"RIFF" + struct.pack("<I", len(body)) + body


def avix_extension(payload_size: int) -> bytes:
    movi = _list(b"movi", _chunk(b"00dc", bytes(payload_size)))
    body = b"AVIX" + movi
    return b"RIFF" + struct.pack("<I", len(body)) + body


def wav(seconds: float = 6.0) -> bytes:
    fmt = struct.pack("<HHIIHH", 1, 2, 44100, 44100 * 4, 4, 16)
    data = bytes((i * 3) % 256 for i in range(int(44100 * 4 * seconds)))
    body = b"WAVE" + _chunk(b"fmt ", fmt) + _chunk(b"data", data)
    return b"RIFF" + struct.pack("<I", len(body)) + body


_ASF_HEADER = bytes.fromhex("3026B2758E66CF11A6D900AA0062CE6C")
_ASF_DATA = bytes.fromhex("3626B2758E66CF11A6D900AA0062CE6C")
_ASF_FILE_PROPS = bytes.fromhex("A1DCAB8C47A9CF118EE400C00C205365")
_ASF_STREAM_PROPS = bytes.fromhex("9107DCB7B7A9CF118EE600C00C205365")
_ASF_VIDEO = bytes.fromhex("C0EF19BC4D5BCF11A8FD00805F5C442B")
_ASF_AUDIO = bytes.fromhex("409E69F84D5BCF11A8FD00805F5C442B")
_ASF_SIMPLE_INDEX = bytes.fromhex("90080033B1E5CF1189F400A0C90349CB")


def asf(data_size: int = 1_500_000, video: bool = True, broadcast: bool = False,
        file_size_override: int | None = None) -> bytes:
    stream = _ASF_STREAM_PROPS + struct.pack("<Q", 24 + 16 + 16) + (_ASF_VIDEO if video else _ASF_AUDIO) + bytes(16)
    data_obj = _ASF_DATA + struct.pack("<Q", 50 + data_size) + bytes(26) + bytes(
        (i * 11) % 256 for i in range(data_size)
    )
    index = _ASF_SIMPLE_INDEX + struct.pack("<Q", 24 + 4000) + bytes(4000)
    fp_len = 104
    header_size = 30 + fp_len + len(stream)
    total = header_size + len(data_obj) + len(index)
    file_size = total if file_size_override is None else file_size_override
    fp = (
        _ASF_FILE_PROPS + struct.pack("<Q", fp_len) + bytes(16)
        + struct.pack("<QQQ", file_size, 0, 100) + bytes(24)
        + struct.pack("<I", 1 if broadcast else 2) + bytes(fp_len - 92)
    )
    header = _ASF_HEADER + struct.pack("<QI", header_size, 2) + b"\x01\x02" + fp + stream
    return header + data_obj + index


def _mpeg2_pack_header() -> bytes:
    return b"\x00\x00\x01\xba" + bytes([0x44, 0, 0x04, 0, 0x04, 0x01, 0x01, 0x89, 0xC3, 0xF8])


def _mpeg1_pack_header() -> bytes:
    return b"\x00\x00\x01\xba" + bytes([0x21, 0, 0x01, 0, 0x01, 0x80, 0x00, 0x01])


def mpeg_ps(packs: int = 1200, mpeg1: bool = False, end_code: bool = True) -> bytes:
    out = bytearray()
    for i in range(packs):
        pack = _mpeg1_pack_header() if mpeg1 else _mpeg2_pack_header()
        payload = bytearray(((i + j) % 200) + 20 for j in range(2048 - len(pack) - 6))
        if i % 15 == 0:  # GOP: an embedded sequence header, like real streams
            payload[0:12] = b"\x00\x00\x01\xb3\x2d\x01\xe0\x24\xff\xff\xe0\x00"
        out += pack + b"\x00\x00\x01\xe0" + struct.pack(">H", len(payload)) + payload
    if end_code:
        out += b"\x00\x00\x01\xb9"
    return bytes(out)


def bmp24(width: int = 640, height: int = 480, declared: int | None = None) -> bytes:
    row = ((width * 24 + 31) // 32) * 4
    pixels = bytes((i % 251) for i in range(row * height))
    size = 54 + len(pixels)
    dib = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(pixels), 2835, 2835, 0, 0)
    return b"BM" + struct.pack("<IHHI", size if declared is None else declared, 0, 0, 54) + dib + pixels


def _scan(content: bytes) -> list[dict]:
    fd, path = tempfile.mkstemp()
    try:
        os.write(fd, content)
        os.close(fd)
        return FileCarver().scan(path)
    finally:
        os.unlink(path)


def _pad(n: int = 4096) -> bytes:
    return b"\xee" * n


# ── AVI / RIFF ────────────────────────────────────────────────────────────────


class TestRiff:
    def test_mjpeg_avi_exact_size_and_frames_not_reported(self):
        avi = mjpeg_avi()
        assert len(avi) > 2 * 1024 * 1024
        found = _scan(_pad() + avi + _pad())
        avis = [f for f in found if f["type"] == "AVI"]
        assert len(avis) == 1
        assert avis[0]["offset"] == 4096
        assert avis[0]["size_bytes"] == len(avi)
        assert avis[0]["integrity"] == 100
        assert not [f for f in found if f["type"] == "JPG"], "MJPEG frames must not be separate photos"

    def test_photo_after_avi_is_still_found(self):
        avi = mjpeg_avi(frames=40)
        photo_at = 4096 + len(avi) + 512
        content = _pad() + avi + b"\x00" * 512 + _jpeg_frame(999, 30_000) + _pad()
        found = _scan(content)
        jpgs = [f for f in found if f["type"] == "JPG"]
        assert [f["offset"] for f in jpgs] == [photo_at]

    def test_opendml_avix_blocks_are_included(self):
        first = mjpeg_avi(frames=30)
        ext = avix_extension(700_000)
        found = _scan(_pad() + first + ext + _pad())
        avis = [f for f in found if f["type"] == "AVI"]
        assert len(avis) == 1
        assert avis[0]["size_bytes"] == len(first) + len(ext)

    def test_unfinalised_avi_keeps_real_chunks(self):
        avi = bytearray(mjpeg_avi(frames=20))
        avi[4:8] = b"\x00\x00\x00\x00"  # camera stopped before writing the size
        found = _scan(_pad() + bytes(avi) + b"\x00" * 8192)
        avis = [f for f in found if f["type"] == "AVI"]
        assert len(avis) == 1
        assert avis[0]["size_bytes"] == len(avi)
        assert avis[0]["integrity"] == 70

    def test_truncated_avi_is_not_trusted(self):
        avi = mjpeg_avi(frames=60)
        cut = avi[: len(avi) // 2]
        found = _scan(_pad() + cut + b"\xee" * 65536)
        avis = [f for f in found if f["type"] == "AVI"]
        assert avis and avis[0]["integrity"] == 70

    def test_wav_exact(self):
        w = wav()
        found = _scan(_pad() + w + _pad())
        wavs = [f for f in found if f["type"] == "WAV"]
        assert len(wavs) == 1 and wavs[0]["size_bytes"] == len(w) and wavs[0]["integrity"] == 100

    def test_videocd_dat(self):
        dat = mjpeg_avi(frames=5, form=b"CDXA")
        found = _scan(_pad() + dat + _pad())
        assert [f["type"] for f in found if f["offset"] == 4096] == ["DAT"]

    def test_unknown_riff_form_rejected(self):
        p = RiffPlugin()
        assert not p.validate_mime(b"RIFF" + struct.pack("<I", 100) + b"XXXX" + b"LIST")
        assert p.validate_mime(b"RIFF" + struct.pack("<I", 100) + b"AVI " + b"LIST")


# ── ASF / WMV / WMA ──────────────────────────────────────────────────────────


class TestAsf:
    def test_wmv_exact_size(self):
        f = asf()
        found = _scan(_pad() + f + _pad())
        hits = [x for x in found if x["offset"] == 4096]
        assert len(hits) == 1
        assert hits[0]["type"] == "WMV"
        assert hits[0]["size_bytes"] == len(f)
        assert hits[0]["integrity"] == 100

    def test_audio_only_is_wma(self):
        found = _scan(_pad() + asf(video=False) + _pad())
        assert [x["type"] for x in found if x["offset"] == 4096] == ["WMA"]

    def test_broadcast_file_uses_header_data_and_index(self):
        f = asf(broadcast=True, file_size_override=0)
        found = _scan(_pad() + f + _pad())
        hit = next(x for x in found if x["offset"] == 4096)
        assert hit["size_bytes"] == len(f)
        assert hit["integrity"] == 75

    def test_invalid_header_rejected(self):
        bad = bytearray(asf())
        bad[28:30] = b"\x00\x00"
        assert not AsfPlugin().validate_mime(bytes(bad[:4096]))


# ── MPEG ──────────────────────────────────────────────────────────────────────


class TestMpeg:
    def test_mpeg2_program_stream_exact_and_single(self):
        m = mpeg_ps()
        assert len(m) > 2 * 1024 * 1024
        found = _scan(_pad() + m + _pad())
        mpgs = [f for f in found if f["type"] in ("MPG", "M2V", "VOB")]
        assert len(mpgs) == 1, f"pack/sequence headers inside the file leaked: {len(mpgs)}"
        assert mpgs[0]["offset"] == 4096
        assert mpgs[0]["size_bytes"] == len(m)
        assert mpgs[0]["integrity"] == 100

    def test_mpeg1_without_end_code(self):
        m = mpeg_ps(packs=400, mpeg1=True, end_code=False)
        found = _scan(_pad() + m + b"\x00" * 8192)
        mpgs = [f for f in found if f["type"] == "MPG"]
        assert len(mpgs) == 1
        assert mpgs[0]["size_bytes"] == len(m)
        assert mpgs[0]["integrity"] == 75

    def test_pack_marker_bits_reject_random_start_codes(self):
        assert _pack_length(_mpeg2_pack_header()) == 14
        assert _pack_length(_mpeg1_pack_header()) == 12
        assert _pack_length(b"\x00\x00\x01\xba" + bytes(10)) == 0
        assert not MpegPlugin().validate_mime(b"\x00\x00\x01\xba" + b"\xff" * 20)

    def test_elementary_stream_to_end_code(self):
        es = (
            b"\x00\x00\x01\xb3\x2d\x01\xe0\x24\xff\xff\xe0\x00"
            + b"\x00\x00\x01\xb8\x00\x08\x00\x00"  # GOP
            + b"\x00\x00\x01\x00\x00\x0f\xff\xf8"  # picture
            + bytes((i % 200) + 20 for i in range(900_000))
            + b"\x00\x00\x01\xb7"
        )
        found = _scan(_pad() + es + _pad())
        hit = next(f for f in found if f["offset"] == 4096)
        assert hit["type"] == "M2V"
        assert hit["size_bytes"] == len(es)


# ── BMP ───────────────────────────────────────────────────────────────────────


class TestBmp:
    def test_exact_size_beyond_block(self):
        b = bmp24(640, 480)  # ~900 KB, larger than the 512 KB block
        found = _scan(_pad() + b + _pad())
        hit = next(f for f in found if f["type"] == "BMP")
        assert hit["size_bytes"] == len(b) and hit["integrity"] == 100

    def test_declared_size_zero_uses_computed(self):
        b = bmp24(100, 50, declared=0)
        found = _scan(_pad() + b + _pad())
        hit = next(f for f in found if f["type"] == "BMP")
        assert hit["size_bytes"] == len(b)

    def test_rejects_garbage(self):
        p = BmpPlugin()
        assert not p.validate_mime(b"BM" + bytes(60))
        assert not p.validate_mime(b"BMxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
        assert p.validate_mime(bmp24(10, 10)[:64])


# ── Shared machinery ─────────────────────────────────────────────────────────


class TestClaimSet:
    def test_contains_and_merge(self):
        c = ClaimSet()
        c.add(100, 200)
        c.add(300, 400)
        assert c.contains(100) and c.contains(199) and not c.contains(200)
        assert not c.contains(250)
        c.add(150, 350)
        assert len(c) == 1 and c.contains(250) and not c.contains(400)

    def test_empty_range_ignored(self):
        c = ClaimSet()
        c.add(10, 10)
        assert len(c) == 0 and not c.contains(10)


def test_lookahead_reader_unaligned(tmp_path):
    p = tmp_path / "d.bin"
    data = bytes(i % 256 for i in range(10_000))
    p.write_bytes(data)
    r = _LookaheadReader(str(p))
    try:
        assert r.read_at(1234, 777) == data[1234:2011]
        assert r.read_at(9990, 100) == data[9990:]
        assert r.read_at(20_000, 10) == b""
    finally:
        r.close()
    assert _LookaheadReader(str(tmp_path / "missing")).read_at(0, 10) == b""


def test_native_path_window_plus_read_at_matches_python_scan(tmp_path):
    """The native engine validates with a 4 MB window + read_at: same answers."""
    avi = mjpeg_avi(frames=250)  # > 4 MB, bigger than the native window
    content = _pad() + avi + _pad()
    src = tmp_path / "img.bin"
    src.write_bytes(content)
    carver = FileCarver()
    claims = ClaimSet()
    with open(src, "rb") as fh:
        def read_at(off: int, n: int) -> bytes:
            fh.seek(off)
            return fh.read(n)

        fh.seek(4096)
        window = fh.read(4 * 1024 * 1024)
        info, reason = carver.build_file_info_from_candidate(
            signature_id=carver.signature_id(".avi", b"RIFF"),
            candidate_offset=4096, data=window, data_base_offset=4096,
            device=str(src), counter={}, read_at=read_at, claims=claims,
        )
    assert reason is None and info is not None
    assert info["size_bytes"] == len(avi) and info["integrity"] == 100
    assert claims.contains(4096 + 100_000)


@pytest.mark.parametrize("builder", [mjpeg_avi, asf, mpeg_ps])
def test_container_sizes_are_never_the_old_guesses(builder):
    blob = builder()
    found = _scan(_pad() + blob + _pad())
    assert found
    for f in found:
        assert f["size_kb"] < 100_000, f
