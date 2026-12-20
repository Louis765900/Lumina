"""
Noise filtering: chance signature matches are rejected and real files are
sized exactly and claimed.

Compressed data (JPEG, MP3, ZIP, video) looks random, and 2-3 byte
signatures (MP3/AAC frame sync, "MZ", "BZh", "FWS"…) appear in it every
few hundred kilobytes. Before these checks, 32 MB of random bytes gave
3,501 "recovered" files. Camera photos were also cut at the end of their
EXIF thumbnail, with the thumbnail and the EXIF TIFF header reported as two
more files.
"""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import random
import struct
import tarfile
import zlib

import pytest

from app.core.file_carver import FileCarver
from app.plugins.carvers._legacy_checks import CHECKS
from tests.test_video_sizing import _jpeg_frame, _pad, _scan

BLOCK = 512 * 1024  # scan block for small sources: files below cross it


def _rand(n: int, seed: int) -> bytes:
    return random.Random(seed).randbytes(n)


def _entropy(n: int, seed: int = 0) -> bytes:
    """Bytes without 0xFF, like JPEG entropy data with no stuffing."""
    return bytes(b if b != 0xFF else 0x7F for b in _rand(n, seed))


def _types(found: list[dict]) -> list[str]:
    return [f["type"] for f in found]


# ── Builders ──────────────────────────────────────────────────────────────────


def _seg(marker: int, payload: bytes) -> bytes:
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload


def exif_app1(thumb: bytes) -> bytes:
    """APP1 Exif block: TIFF header, IFD0 (Make), IFD1 with a JPEG thumbnail."""
    make = b"Canon\x00"
    ifd0_size = 2 + 12 + 4
    make_off = 8 + ifd0_size
    ifd1_off = make_off + len(make)
    thumb_off = ifd1_off + 2 + 24 + 4
    ifd0 = struct.pack("<HHHII", 1, 0x010F, 2, len(make), make_off) + struct.pack("<I", ifd1_off)
    ifd1 = (
        struct.pack("<H", 2)
        + struct.pack("<HHII", 0x0201, 4, 1, thumb_off)
        + struct.pack("<HHII", 0x0202, 4, 1, len(thumb))
        + struct.pack("<I", 0)
    )
    tiff = b"II*\x00" + struct.pack("<I", 8) + ifd0 + make + ifd1 + thumb
    return _seg(0xE1, b"Exif\x00\x00" + tiff)


def camera_jpeg(size: int = 900_000, seed: int = 1) -> bytes:
    """A camera-style photo: Exif APP1 holding a full thumbnail JPEG."""
    head = (
        b"\xff\xd8"
        + exif_app1(_jpeg_frame(3, 6000))
        + _seg(0xDB, b"\x00" + bytes(64))
        + _seg(0xC0, b"\x08\x04\xb0\x06\x40\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01")
        + _seg(0xC4, b"\x00" + bytes(16) + b"\x00")
        + _seg(0xDA, b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00")
    )
    body = bytearray(_entropy(size - len(head) - 2, seed))
    for i in range(1000, len(body) - 10, 50_000):  # stuffing and restart markers
        body[i : i + 2] = b"\xff\x00"
        body[i + 20 : i + 22] = b"\xff\xd3"
    return head + bytes(body) + b"\xff\xd9"


def png_chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png_file(idat_bytes: int = 700_000, seed: int = 2) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", _rand(idat_bytes // 2, seed))
        + png_chunk(b"IDAT", _rand(idat_bytes // 2, seed + 1))
        + png_chunk(b"IEND", b"")
    )


def gif_file(frames: int = 3, seed: int = 3) -> bytes:
    """GIF89a whose image data is full of 0x3B (the trailer byte)."""
    out = bytearray(b"GIF89a" + struct.pack("<HH", 200, 100) + b"\xf7\x00\x00" + bytes(768))
    out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
    for n in range(frames):
        out += b"\x21\xf9\x04\x00\x0a\x00\x00\x00"
        out += b"\x2c" + struct.pack("<HHHH", 0, 0, 200, 100) + b"\x00\x08"
        data = bytes(b if b else 0x3B for b in _rand(20_000, seed + n))
        for i in range(0, len(data), 255):
            block = data[i : i + 255]
            out += bytes([len(block)]) + block
        out += b"\x00"
    return bytes(out) + b"\x3b"


def mp3_frames(count: int, seed: int = 4) -> bytes:
    """MPEG-1 Layer III, 128 kbit/s, 44.1 kHz: 417-byte frames."""
    rng = random.Random(seed)
    return b"".join(b"\xff\xfb\x90\x00" + rng.randbytes(413) for _ in range(count))


def id3v2(payload: int = 3000) -> bytes:
    size = payload
    syncsafe = bytes([(size >> 21) & 0x7F, (size >> 14) & 0x7F, (size >> 7) & 0x7F, size & 0x7F])
    return (
        b"ID3\x03\x00\x00"
        + syncsafe
        + b"TIT2"
        + struct.pack(">I", 6)
        + b"\x00\x00\x00Noel"
        + bytes(payload - 16)
    )


def adts_frames(count: int, seed: int = 5) -> bytes:
    rng = random.Random(seed)
    out = bytearray()
    for _ in range(count):
        length = 300 + rng.randrange(100)
        hdr = bytes(
            [
                0xFF,
                0xF1,
                0x50,
                0x80 | (length >> 11),
                (length >> 3) & 0xFF,
                ((length & 7) << 5) | 0x1F,
                0xFC,
            ]
        )
        out += hdr + rng.randbytes(length - 7)
    return bytes(out)


def pe_file(payload: bytes = b"", dll: bool = False) -> bytes:
    """Minimal PE32 with two sections; `payload` goes into .rsrc."""
    rsrc = payload + bytes(-len(payload) % 512) if payload else bytes(512)
    text = bytes(range(256)) * 16  # 4096 bytes
    opt = bytearray(0xE0)
    struct.pack_into("<H", opt, 0, 0x10B)
    struct.pack_into("<I", opt, 32, 0x1000)  # section alignment
    struct.pack_into("<I", opt, 36, 0x200)  # file alignment
    struct.pack_into("<I", opt, 60, 0x400)  # size of headers
    struct.pack_into("<H", opt, 68, 2)  # GUI subsystem
    struct.pack_into("<I", opt, 92, 16)
    coff = struct.pack("<HHIIIHH", 0x14C, 2, 0, 0, 0, 0xE0, 0x2102 if dll else 0x0102)
    sections = b".text\x00\x00\x00" + struct.pack(
        "<IIIIIIHHI", len(text), 0x1000, len(text), 0x400, 0, 0, 0, 0, 0
    )
    sections += b".rsrc\x00\x00\x00" + struct.pack(
        "<IIIIIIHHI", len(rsrc), 0x2000, len(rsrc), 0x400 + len(text), 0, 0, 0, 0, 0
    )
    mz = bytearray(0x80)
    mz[:2] = b"MZ"
    struct.pack_into("<I", mz, 0x3C, 0x80)
    head = bytes(mz) + b"PE\x00\x00" + coff + bytes(opt) + sections
    return head + bytes(0x400 - len(head)) + text + rsrc


def ole2_file(streams: dict[str, bytes]) -> bytes:
    """Version-3 compound file (512-byte sectors), streams in regular sectors."""
    ss = 512
    sectors: list[bytes] = []
    fat: list[int] = []
    entries = []
    for name, data in streams.items():
        data = data + bytes(max(4096 - len(data), 0))  # stay out of the mini-stream
        first = len(sectors) + 2  # sector 0 = FAT, sector 1 = directory
        n = -(-len(data) // ss)
        for k in range(n):
            sectors.append(data[k * ss : (k + 1) * ss].ljust(ss, b"\x00"))
        entries.append((name, first, len(data), n))
    fat = [0xFFFFFFFD, 0xFFFFFFFE]
    for _name, first, _size, n in entries:
        fat += [first + k + 1 for k in range(n - 1)] + [0xFFFFFFFE]
    assert len(fat) <= 128

    def dir_entry(
        name: str,
        kind: int,
        start: int,
        size: int,
        child: int = 0xFFFFFFFF,
        right: int = 0xFFFFFFFF,
    ) -> bytes:
        raw = name.encode("utf-16-le") + b"\x00\x00"
        e = bytearray(128)
        e[: len(raw)] = raw
        struct.pack_into("<HBB", e, 0x40, len(raw), kind, 1)
        struct.pack_into("<III", e, 0x44, 0xFFFFFFFF, right, child)
        struct.pack_into("<II", e, 0x74, start, size)
        return bytes(e)

    dirs = [dir_entry("Root Entry", 5, 0xFFFFFFFE, 0, child=1)]
    for i, (name, first, size, _n) in enumerate(entries):
        right = i + 2 if i + 1 < len(entries) else 0xFFFFFFFF
        dirs.append(dir_entry(name, 2, first, size, right=right))
    directory = b"".join(dirs).ljust(ss, b"\x00")
    header = bytearray(512)
    header[:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHHH", header, 0x18, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<IIIIIIII", header, 0x2C, 1, 1, 0, 4096, 0xFFFFFFFE, 0, 0xFFFFFFFE, 0)
    difat = [0] + [0xFFFFFFFF] * 108
    struct.pack_into("<109I", header, 0x4C, *difat)
    fat_sector = struct.pack(f"<{len(fat)}I", *fat).ljust(ss, b"\xff")
    return bytes(header) + fat_sector + directory + b"".join(sectors)


def tiff_file(
    width: int = 400, height: int = 300, strips: int = 3, big_endian: bool = False
) -> bytes:
    e = ">" if big_endian else "<"
    row = width * 3
    per = -(-height // strips)
    data = [_rand(row * min(per, height - i * per), 10 + i) for i in range(strips)]
    entries = 9
    ifd_size = 2 + 12 * entries + 4
    offsets_at = 8 + ifd_size
    counts_at = offsets_at + 4 * strips
    bps_at = counts_at + 4 * strips
    data_at = bps_at + 6
    offs, pos = [], data_at
    for d in data:
        offs.append(pos)
        pos += len(d)

    def ent(tag: int, typ: int, count: int, value: int) -> bytes:
        if typ == 3 and count == 1:
            return struct.pack(e + "HHIHH", tag, typ, count, value, 0)
        return struct.pack(e + "HHII", tag, typ, count, value)

    ifd = (
        struct.pack(e + "H", entries)
        + b"".join(
            [
                ent(256, 4, 1, width),
                ent(257, 4, 1, height),
                ent(258, 3, 3, bps_at),
                ent(259, 3, 1, 1),
                ent(262, 3, 1, 2),
                ent(273, 4, strips, offsets_at),
                ent(277, 3, 1, 3),
                ent(278, 4, 1, per),
                ent(279, 4, strips, counts_at),
            ]
        )
        + struct.pack(e + "I", 0)
    )
    head = (b"MM\x00*" if big_endian else b"II*\x00") + struct.pack(e + "I", 8)
    return (
        head
        + ifd
        + struct.pack(f"{e}{strips}I", *offs)
        + struct.pack(f"{e}{strips}I", *(len(d) for d in data))
        + struct.pack(e + "HHH", 8, 8, 8)
        + b"".join(data)
    )


# ── Chance matches ────────────────────────────────────────────────────────────


class TestRandomData:
    def test_random_bytes_give_no_files(self):
        assert _scan(_rand(8 * 1024 * 1024, 2026)) == []

    def test_signatures_followed_by_garbage_are_rejected(self):
        carver = FileCarver()
        headers = [
            h for h in carver._header_map if h in CHECKS or carver._header_map[h][2] is not None
        ]
        parts = []
        for i, header in enumerate(sorted(headers)):
            for k in range(8):
                parts.append(header + _rand(6000, i * 100 + k) + bytes(512))
        found = _scan(b"".join(parts))
        assert found == [], _types(found)


# ── Photos and images ─────────────────────────────────────────────────────────


class TestJpeg:
    def test_camera_photo_not_cut_at_exif_thumbnail(self):
        photo = camera_jpeg()
        assert len(photo) > BLOCK
        found = _scan(_pad() + photo + _pad())
        assert _types(found) == ["JPG"]
        assert found[0]["offset"] == 4096
        assert found[0]["size_bytes"] == len(photo)
        assert found[0]["integrity"] == 100

    def test_photos_back_to_back(self):
        photos = [camera_jpeg(300_000 + 1000 * i, seed=i) for i in range(4)]
        found = _scan(_pad() + b"".join(photos) + _pad())
        assert [f["size_bytes"] for f in found] == [len(p) for p in photos]

    def test_truncated_photo_scored_70_and_next_file_kept(self):
        photo = camera_jpeg()
        cut = photo[:400_000]
        png = png_file(20_000)
        found = _scan(_pad() + cut + png + _pad())
        jpgs = [f for f in found if f["type"] == "JPG" and f["offset"] == 4096]
        assert jpgs and jpgs[0]["integrity"] == 70
        pngs = [f for f in found if f["type"] == "PNG"]
        assert len(pngs) == 1 and pngs[0]["size_bytes"] == len(png)

    def test_unwalkable_header_rejected(self):
        fake = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x42" * 5000
        assert _scan(_pad() + fake + _pad()) == []


class TestPngGif:
    def test_png_exact_across_block(self):
        png = png_file()
        assert len(png) > BLOCK
        found = _scan(_pad() + png + _pad())
        assert _types(found) == ["PNG"]
        assert found[0]["size_bytes"] == len(png)
        assert found[0]["integrity"] == 100

    def test_png_bad_crc_stops_at_last_good_chunk(self):
        png = bytearray(png_file(40_000))
        second_idat = png.index(b"IDAT", 40)
        png[second_idat + 100] ^= 0xFF  # corrupt the second IDAT
        found = _scan(_pad() + bytes(png) + _pad())
        assert found[0]["integrity"] == 70
        assert found[0]["size_bytes"] < len(png)

    def test_gif_not_cut_at_first_3b_byte(self):
        gif = gif_file()
        assert gif.count(b"\x3b") > 100
        found = _scan(_pad() + gif + _pad())
        assert _types(found) == ["GIF"]
        assert found[0]["size_bytes"] == len(gif)
        assert found[0]["integrity"] == 100


class TestTiff:
    @pytest.mark.parametrize("big_endian", [False, True])
    def test_tiff_exact(self, big_endian):
        tif = tiff_file(big_endian=big_endian)
        assert len(tif) > 300_000
        found = _scan(_pad() + tif + _pad())
        assert _types(found) == ["TIFF"]
        assert found[0]["size_bytes"] == len(tif)

    def test_exif_tiff_header_not_reported(self):
        found = _scan(_pad() + camera_jpeg(200_000) + _pad())
        assert "TIFF" not in _types(found)


# ── Audio ─────────────────────────────────────────────────────────────────────


class TestMpegAudio:
    def test_mp3_with_tags_exact(self):
        tag1 = b"TAG" + b"Noel".ljust(125, b"\x00")
        mp3 = id3v2() + mp3_frames(1500) + tag1
        found = _scan(_pad() + mp3 + _pad())
        assert _types(found) == ["MP3"]
        assert found[0]["size_bytes"] == len(mp3)
        assert found[0]["integrity"] == 100

    def test_mp3_without_tags(self):
        mp3 = mp3_frames(200)
        found = _scan(_pad() + mp3 + _pad())
        assert _types(found) == ["MP3"]
        assert found[0]["size_bytes"] == len(mp3)
        assert found[0]["integrity"] == 90

    def test_too_few_frames_rejected(self):
        assert _scan(_pad() + mp3_frames(3) + _pad()) == []

    def test_aac_adts_exact(self):
        aac = adts_frames(400)
        found = _scan(_pad() + aac + _pad())
        assert _types(found) == ["AAC"]
        assert found[0]["size_bytes"] == len(aac)


# ── Containers that hide what they hold ───────────────────────────────────────


class TestContainers:
    def test_pe_exact_and_resources_hidden(self):
        exe = pe_file(payload=_jpeg_frame(1, 30_000) + gif_file(1))
        found = _scan(_pad() + exe + _pad())
        assert _types(found) == ["EXE"]
        assert found[0]["size_bytes"] == len(exe)

    def test_dll_extension(self):
        found = _scan(_pad() + pe_file(dll=True) + _pad())
        assert _types(found) == ["DLL"]

    def test_mz_without_pe_rejected(self):
        dos = b"MZ" + bytes(0x3A) + struct.pack("<I", 0x80) + _rand(4000, 9)
        assert _scan(_pad() + dos + _pad()) == []

    def test_thumbs_db_hides_its_thumbnails(self):
        db = ole2_file({"Catalog": bytes(600), "1": b"\x0c\x00\x00\x00" + _jpeg_frame(2, 5000)})
        found = _scan(_pad() + db + _pad())
        assert _types(found) == ["DB"]
        assert found[0]["size_bytes"] == len(db)

    def test_word_document(self):
        doc = ole2_file({"WordDocument": _rand(9000, 6), "1Table": bytes(5000)})
        found = _scan(_pad() + doc + _pad())
        assert _types(found) == ["DOC"]
        assert found[0]["size_bytes"] == len(doc)


# ── Legacy signatures with checks ─────────────────────────────────────────────


def _text(n: int = 400_000) -> bytes:
    return "\n".join(f"ligne {i} de texte" for i in range(n // 16)).encode()


class TestLegacyChecks:
    def test_gzip_exact(self):
        gz = gzip.compress(_text())
        found = _scan(_pad() + gz + _pad())
        assert _types(found) == ["GZ"]
        assert found[0]["size_bytes"] == len(gz)
        assert found[0]["integrity"] == 100

    def test_bzip2_exact(self):
        bz = bz2.compress(_text())
        found = _scan(_pad() + bz + _pad())
        assert _types(found) == ["BZ2"]
        assert found[0]["size_bytes"] == len(bz)

    def test_xz_exact(self):
        xz = lzma.compress(_text())
        found = _scan(_pad() + xz + _pad())
        assert _types(found) == ["XZ"]
        assert found[0]["size_bytes"] == len(xz)

    def test_tar_starts_at_header_not_at_magic(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for i in range(3):
                data = _text(5000 + i)
                info = tarfile.TarInfo(f"f{i}.txt")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        raw = buf.getvalue()
        found = _scan(_pad() + raw + _pad())
        assert _types(found) == ["TAR"]
        assert found[0]["offset"] == 4096
        assert found[0]["size_bytes"] <= len(raw)
        assert raw[found[0]["size_bytes"] :] == bytes(len(raw) - found[0]["size_bytes"])

    def test_iso_starts_32k_before_magic(self):
        blocks = 40
        iso = bytearray(blocks * 2048)
        pvd = bytearray(2048)
        pvd[0:7] = b"\x01CD001\x01"
        struct.pack_into("<I", pvd, 80, blocks)
        struct.pack_into("<H", pvd, 128, 2048)
        iso[0x8000:0x8800] = pvd
        iso[0x8800:0x8807] = b"\xffCD001\x01"
        found = _scan(_pad(40960) + bytes(iso) + _pad())
        assert _types(found) == ["ISO"]
        assert found[0]["offset"] == 40960
        assert found[0]["size_bytes"] == len(iso)

    def test_rtf_closed_by_matching_brace(self):
        rtf = rb"{\rtf1\ansi{\fonttbl{\f0 Arial;}}\f0 Un \{ deux \} {\b trois}\par}"
        found = _scan(_pad() + rtf + _pad())
        assert _types(found) == ["RTF"]
        assert found[0]["size_bytes"] == len(rtf)

    def test_7z_exact(self):
        body = _rand(20_000, 7)
        next_hdr = b"\x01\x04\x06\x00"
        start = struct.pack("<QQI", len(body), len(next_hdr), zlib.crc32(next_hdr))
        sz = (
            b"7z\xbc\xaf\x27\x1c\x00\x04"
            + struct.pack("<I", zlib.crc32(start))
            + start
            + body
            + next_hdr
        )
        found = _scan(_pad() + sz + _pad())
        assert _types(found) == ["7Z"]
        assert found[0]["size_bytes"] == len(sz)

    def test_swf_uncompressed_exact(self):
        body = b"\x78\x00\x05\x5f\x00\x00\x0f\xa0\x00\x00\x18\x01\x00" + _rand(30_000, 8)
        swf = b"FWS\x06" + struct.pack("<I", 8 + len(body)) + body
        found = _scan(_pad() + swf + _pad())
        assert _types(found) == ["SWF"]
        assert found[0]["size_bytes"] == len(swf)

    def test_ogg_pages_walked_to_end(self):
        def page(flags: int, seq: int, body: bytes) -> bytes:
            lacing = bytes([255] * (len(body) // 255) + [len(body) % 255])
            return (
                b"OggS\x00"
                + bytes([flags])
                + bytes(8)
                + struct.pack("<II", 77, seq)
                + bytes(4)
                + bytes([len(lacing)])
                + lacing
                + body
            )

        ogg = (
            page(2, 0, b"\x01vorbis" + bytes(23))
            + b"".join(page(0, i, _rand(4000, i)) for i in range(1, 10))
            + page(4, 10, bytes(100))
        )
        found = _scan(_pad() + ogg + _pad())
        assert _types(found) == ["OGG"]
        assert found[0]["size_bytes"] == len(ogg)
        assert found[0]["integrity"] == 100


class TestQuickReject:
    """The native path reads 64 KB per candidate first and only reads the
    4 MB validation window for candidates that pass this check."""

    def test_junk_frame_sync_rejected_real_mp3_kept(self):
        carver = FileCarver()
        sig = FileCarver.signature_id(".mp3", b"\xff\xfb")
        assert carver.quick_reject(sig, b"\xff\xfb" + _rand(5000, 1), 0)
        assert not carver.quick_reject(sig, mp3_frames(20), 0)

    def test_legacy_signature_left_to_full_check(self):
        carver = FileCarver()
        sig = FileCarver.signature_id(".gz", b"\x1f\x8b\x08")
        assert not carver.quick_reject(sig, b"\x1f\x8b\x08" + bytes(100), 0)
        assert carver.quick_reject(sig, b"nothing here", 0)
