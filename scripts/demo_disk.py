"""Build a small, realistic disk image for screenshots and demos.

    python scripts/demo_disk.py out.img

The image is a whole disk: an MBR, one FAT32 partition at sector 2048 and
unallocated space after it. It holds generated photos (scenery drawn with
Pillow, saved as real JPEG/PNG), a PDF and a DOCX in folders with long
names, a few deleted photos (one in a deleted folder) and, in the
unallocated space, photos left by an older partition that only the deep
scan (carving) can find. Nothing in it comes from a real person.
"""

from __future__ import annotations

import io
import math
import random
import sys
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.test_fat_disk_image import SECTOR, FatVolume, make_mbr_disk

# ── Pictures ──────────────────────────────────────────────────────────────────

SUNSET = [(26, 42, 108), (120, 64, 140), (240, 120, 90), (255, 196, 110)]
DAY = [(40, 110, 200), (110, 170, 230), (190, 220, 245), (235, 240, 245)]
DUSK = [(18, 24, 60), (60, 50, 110), (170, 90, 120), (240, 170, 120)]
NIGHT = [(8, 14, 38), (16, 30, 70), (30, 50, 100), (50, 70, 120)]


def _lerp(a: tuple[int, ...], b: tuple[int, ...], t: float) -> tuple[int, ...]:
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b, strict=True))


def _sky(draw: ImageDraw.ImageDraw, w: int, h: int, stops: list[tuple[int, int, int]]) -> None:
    for y in range(h):
        t = y / max(1, h - 1) * (len(stops) - 1)
        i = min(int(t), len(stops) - 2)
        draw.line([(0, y), (w, y)], fill=_lerp(stops[i], stops[i + 1], t - i))


def _ridge(rng: random.Random, w: int, base: float, amp: float) -> list[tuple[float, float]]:
    pts, y = [], base
    for x in range(0, w + 40, 40):
        y += rng.uniform(-amp, amp)
        y = min(max(y, base - amp * 3), base + amp)
        pts.append((x, y))
    return pts


def landscape(
    seed: int, w: int = 1600, h: int = 1200, palette=SUNSET, sea: bool = True
) -> Image.Image:
    rng = random.Random(seed)
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    horizon = int(h * rng.uniform(0.55, 0.66))
    _sky(d, w, horizon, palette)
    sx, sy, sr = (
        rng.randint(w // 5, 4 * w // 5),
        int(horizon * rng.uniform(0.45, 0.8)),
        rng.randint(60, 110),
    )
    glow = Image.new("RGB", (w, h))
    ImageDraw.Draw(glow).ellipse(
        (sx - sr * 3, sy - sr * 3, sx + sr * 3, sy + sr * 3), fill=palette[-1]
    )
    img = Image.blend(img, glow.filter(ImageFilter.GaussianBlur(120)), 0.35)
    d = ImageDraw.Draw(img)
    d.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(255, 236, 190))
    for layer in range(3):
        shade = _lerp(palette[0], (10, 12, 20), 0.35 + layer * 0.2)
        ridge = _ridge(rng, w, horizon - 80 + layer * 40, 28 - layer * 6)
        d.polygon([*ridge, (w, horizon + 2), (0, horizon + 2)], fill=shade)
    if sea:
        for y in range(horizon, h):
            t = (y - horizon) / (h - horizon)
            d.line(
                [(0, y), (w, y)], fill=_lerp(_lerp(palette[-1], palette[0], 0.55), (6, 16, 40), t)
            )
        for _ in range(260):
            y = rng.randint(horizon + 4, h)
            x = sx + rng.gauss(0, 30 + (y - horizon) * 0.25)
            lw = rng.randint(10, 60)
            d.line([(x - lw, y), (x + lw, y)], fill=(255, 220, 170), width=2)
    else:
        for y in range(horizon, h):
            t = (y - horizon) / (h - horizon)
            d.line([(0, y), (w, y)], fill=_lerp((70, 110, 50), (30, 60, 30), t))
    noise = Image.effect_noise((w, h), 40).convert("RGB")
    return Image.blend(img, noise, 0.06)


def christmas(seed: int, w: int = 1600, h: int = 1200) -> Image.Image:
    rng = random.Random(seed)
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    _sky(d, w, h, NIGHT)
    d.rectangle((0, int(h * 0.78), w, h), fill=(225, 232, 245))
    cx, top, base = w // 2 + rng.randint(-200, 200), int(h * 0.18), int(h * 0.8)
    for k in range(4):
        y0 = top + k * (base - top) // 4
        y1 = y0 + (base - top) // 3
        half = 110 + k * 90
        d.polygon([(cx, y0), (cx - half, y1), (cx + half, y1)], fill=(20, 92 - k * 8, 48))
    d.rectangle((cx - 30, base - 4, cx + 30, base + 60), fill=(90, 54, 30))
    star = [
        (
            cx + 46 * math.cos(a) * (1 if i % 2 == 0 else 0.45),
            top - 10 + 46 * math.sin(a) * (1 if i % 2 == 0 else 0.45),
        )
        for i, a in enumerate(-math.pi / 2 + j * math.pi / 5 for j in range(10))
    ]
    d.polygon(star, fill=(255, 214, 90))
    colours = [(255, 80, 80), (255, 210, 90), (120, 200, 255), (255, 140, 220)]
    for _ in range(70):
        y = rng.randint(top + 40, base - 10)
        span = 110 + (y - top) / (base - top) * 340
        x = cx + rng.uniform(-span * 0.45, span * 0.45)
        r = rng.randint(6, 10)
        d.ellipse((x - r, y - r, x + r, y + r), fill=rng.choice(colours))
    for _ in range(500):
        x, y, r = rng.randint(0, w), rng.randint(0, h), rng.choice((1, 2, 2, 3))
        d.ellipse((x - r, y - r, x + r, y + r), fill=(235, 240, 255))
    glow = img.filter(ImageFilter.GaussianBlur(10))
    return Image.blend(img, glow, 0.25)


def jpeg(img: Image.Image, quality: int = 90) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ── Documents ─────────────────────────────────────────────────────────────────


def pdf(title: str, lines: list[str]) -> bytes:
    text = ["BT /F1 22 Tf 72 760 Td (" + title + ") Tj ET"]
    y = 720
    for line in lines:
        text.append(f"BT /F1 12 Tf 72 {y} Td ({line}) Tj ET")
        y -= 18
    stream = "\n".join(text).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
            'package/2006/content-types"><Default Extension="rels" ContentType="application/'
            'vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
            'ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType='
            '"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        z.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.'
            'openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://'
            'schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>',
        )
        z.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.'
            'openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            + body
            + "</w:body></w:document>",
        )
    return buf.getvalue()


# ── Disk ──────────────────────────────────────────────────────────────────────


def delete_file(vol: FatVolume, parent: int, clusters: list[int]) -> None:
    """Mark a file's entries (LFN included) deleted and free its chain."""
    entries = vol.dirs[parent]
    for i, e in enumerate(entries):
        if e[0x0B] != 0x0F and e[0] != 0xE5 and e[0x1A] | e[0x1B] << 8 == clusters[0] & 0xFFFF:
            j = i
            while j > 0 and entries[j - 1][0x0B] == 0x0F:
                j -= 1
            for k in range(j, i + 1):
                entries[k] = b"\xe5" + entries[k][1:]
            break
    for c in clusters:
        vol.fat[c] = 0


PART_LBA = 2048


def build(path: Path, *, size_mb: int = 96) -> None:
    """Write the demo disk to ``path``."""
    vol = FatVolume(bits=32, clusters=12000, spc=8)  # 4 KiB clusters, ~47 MiB
    photos = vol.mkdir(vol.root, "Photos")
    noel = vol.mkdir(photos, "Noël 2003")
    bzh = vol.mkdir(photos, "Vacances Bretagne 2004")
    docs = vol.mkdir(vol.root, "Documents")

    for i in range(4):
        vol.add_file(noel, f"Noël 2003 - {i + 1:02d}.jpg", jpeg(christmas(10 + i)))
    palettes = [SUNSET, DAY, DUSK, SUNSET, DAY, DUSK]
    beach = {
        i: jpeg(landscape(100 + i, palette=pal, sea=i % 3 != 1)) for i, pal in enumerate(palettes)
    }
    for i in (0, 1, 3, 4):
        vol.add_file(bzh, f"Plage de Carnac {i + 1:02d}.jpg", beach[i])
    vol.add_file(
        bzh, "Panorama Quiberon.png", png(landscape(200, 1400, 600, SUNSET).resize((1050, 450)))
    )
    vol.add_file(
        docs,
        "Recettes de famille.pdf",
        pdf(
            "Recettes de famille",
            [
                "Far breton",
                "  - 250 g de farine, 150 g de sucre",
                "  - 4 oeufs, 1 litre de lait",
                "  - pruneaux",
            ],
        ),
    )
    vol.add_file(
        docs, "Lettre au Père Noël.docx", docx(["Cher Père Noël,", "Cette année j'ai été sage."])
    )

    # Deleted after everything is written, the way Windows does it: entries
    # marked 0xE5 and chains freed, data left in place.
    doomed = [
        (noel, vol.add_file(noel, "Noël 2003 - 05.jpg", jpeg(christmas(20)))),
        *((bzh, vol.add_file(bzh, f"Plage de Carnac {i + 1:02d}.jpg", beach[i])) for i in (2, 5)),
    ]
    old = vol.mkdir(photos, "Anniversaire Mamie")
    for i in range(3):
        blob = jpeg(landscape(300 + i, palette=DUSK, sea=False))
        doomed.append((old, vol.add_file(old, f"DSC0{4512 + i}.JPG", blob)))
    for parent, clusters in doomed:
        delete_file(vol, parent, clusters)
    vol.delete_dir(photos, old)

    volume = vol.build()
    total = size_mb * 1024 * 1024 // SECTOR
    disk = bytearray(make_mbr_disk([(PART_LBA, volume, 0x0C)], size_sectors=total))

    # An older partition's photos in the unallocated tail: only carving finds them.
    rng = random.Random(7)
    pos = (PART_LBA * SECTOR + len(volume) + 1024 * 1024) // 4096 * 4096
    for i in range(5):
        blob = jpeg(landscape(400 + i, 1024, 768, rng.choice([SUNSET, DAY, DUSK])), quality=82)
        disk[pos : pos + len(blob)] = blob
        pos = (pos + len(blob) + 300 * 1024) // 4096 * 4096
    path.write_bytes(disk)


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "demo_disk.img")
    build(out)
    print(f"{out} written ({out.stat().st_size // (1024 * 1024)} MiB)")
