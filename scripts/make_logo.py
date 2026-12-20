"""Render the Lumina logo into every file the app and the repository use.

    python scripts/make_logo.py

Sources: assets/logo/lumina.svg (full) and assets/logo/lumina-small.svg
(no disk tracks, larger hub: used for 16-32 px where tracks turn to mush).

Outputs:
    lumina.ico                          16..256 px, used by PyInstaller
    app/ui/assets/lumina.png            256 px, window and title-bar icon
    assets/lumina.png                   256 px, Linux desktop icon (install_linux.sh)
    assets/lumina.icns                  macOS bundle icon (lumina_macos.spec)
    assets/logo/lumina-{64,128,256,512,1024}.png
    docs/assets/banner.png              README header (1600x480)
    docs/assets/social-preview.png      GitHub social preview (1280x640)
"""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageFilter
from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QRadialGradient,
)
from PyQt6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "assets" / "logo"
FULL = LOGO / "lumina.svg"
SMALL = LOGO / "lumina-small.svg"

TAGLINE = "Récupération de données libre et gratuite"
SUBLINE = "Photos · vidéos · documents  —  disques, clés USB, cartes SD"


def render_svg(svg: Path, size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    QSvgRenderer(str(svg)).render(painter)
    painter.end()
    return img


def to_pil(img: QImage) -> Image.Image:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return Image.open(io.BytesIO(bytes(data))).convert("RGBA")


def icon_image(size: int) -> QImage:
    return render_svg(SMALL if size <= 32 else FULL, size)


def write_ico(path: Path) -> None:
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    frames = [to_pil(icon_image(s)) for s in sizes]
    # Pillow writes one entry per size, each from the frame of that size.
    frames[-1].save(path, format="ICO", sizes=[(s, s) for s in sizes], append_images=frames[:-1])


def font(size: int, weight: QFont.Weight) -> QFont:
    f = QFont("Inter")
    f.setPixelSize(size)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def background(painter: QPainter, w: int, h: int) -> None:
    grad = QLinearGradient(0, 0, w, h)
    grad.setColorAt(0.0, QColor("#0E2F5C"))
    grad.setColorAt(0.55, QColor("#163F73"))
    grad.setColorAt(1.0, QColor("#1C6EAE"))
    painter.fillRect(0, 0, w, h, grad)
    glow = QRadialGradient(QPointF(w * 0.86, h * 0.12), h * 0.9)
    glow.setColorAt(0.0, QColor(255, 209, 102, 70))
    glow.setColorAt(1.0, QColor(255, 209, 102, 0))
    painter.fillRect(0, 0, w, h, glow)
    # faint concentric tracks, echoing the platter
    painter.setPen(QColor(255, 255, 255, 18))
    cx, cy = w * 0.86, h * 0.12
    for r in range(80, int(w * 0.9), 46):
        painter.drawEllipse(QPointF(cx, cy), r, r)


def banner(w: int, h: int, logo_px: int, title_px: int, tag_px: int, sub_px: int) -> Image.Image:
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    background(painter, w, h)

    title_f = font(title_px, QFont.Weight.Bold)
    tag_f = font(tag_px, QFont.Weight.DemiBold)
    sub_f = font(sub_px, QFont.Weight.Normal)
    gap = int(logo_px * 0.22)
    painter.setFont(title_f)
    text_w = max(
        painter.fontMetrics().horizontalAdvance("Lumina"),
        QFontWidth(tag_f, TAGLINE),
        QFontWidth(sub_f, SUBLINE),
    )
    x0 = (w - (logo_px + gap + text_w)) // 2
    y0 = (h - logo_px) // 2

    tx = x0 + logo_px + gap
    block = title_px + tag_px * 1.6 + sub_px * 1.6
    top = (h - block) / 2
    painter.setPen(QColor("#FFFFFF"))
    painter.setFont(title_f)
    painter.drawText(
        QRectF(tx, top - title_px * 0.15, text_w + 10, title_px * 1.25),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        "Lumina",
    )
    painter.setPen(QColor("#FFE29A"))
    painter.setFont(tag_f)
    y = top + title_px * 1.15
    painter.drawText(QRectF(tx, y, text_w + 10, tag_px * 1.5), Qt.AlignmentFlag.AlignLeft, TAGLINE)
    painter.setPen(QColor(220, 230, 245, 220))
    painter.setFont(sub_f)
    painter.drawText(
        QRectF(tx, y + tag_px * 1.6, text_w + 10, sub_px * 1.5), Qt.AlignmentFlag.AlignLeft, SUBLINE
    )
    painter.end()

    # Logo over a soft shadow, composed in Pillow (Qt has no cheap blur).
    out = to_pil(img)
    shadow = Image.new("RGBA", out.size, (0, 0, 0, 0))
    mask = to_pil(render_svg(FULL, logo_px)).getchannel("A").point(lambda a: a * 0.55)
    shadow.paste((4, 14, 32, 255), (x0, y0 + logo_px // 18), mask)
    out = Image.alpha_composite(out, shadow.filter(ImageFilter.GaussianBlur(logo_px / 14)))
    logo = to_pil(render_svg(FULL, logo_px * 2)).resize((logo_px, logo_px), Image.LANCZOS)
    out.alpha_composite(logo, (x0, y0))
    return out.convert("RGB")


def QFontWidth(f: QFont, text: str) -> int:
    from PyQt6.QtGui import QFontMetrics

    return QFontMetrics(f).horizontalAdvance(text)


def main() -> int:
    app = QGuiApplication(sys.argv)  # noqa: F841 - fonts need an application
    (ROOT / "app" / "ui" / "assets").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs" / "assets").mkdir(parents=True, exist_ok=True)

    write_ico(ROOT / "lumina.ico")
    icon_image(256).save(str(ROOT / "app" / "ui" / "assets" / "lumina.png"))
    for size in (64, 128, 256, 512, 1024):
        icon_image(size).save(str(LOGO / f"lumina-{size}.png"))
    icon_image(256).save(str(ROOT / "assets" / "lumina.png"))
    to_pil(icon_image(1024)).save(ROOT / "assets" / "lumina.icns", format="ICNS")
    banner(1600, 480, 260, 132, 40, 28).save(ROOT / "docs" / "assets" / "banner.png", optimize=True)
    banner(1280, 640, 280, 124, 38, 27).save(
        ROOT / "docs" / "assets" / "social-preview.png", optimize=True
    )
    print("logo files written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
