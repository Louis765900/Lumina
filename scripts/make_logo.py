"""Render the Lumina logo into every file the app and the repository use.

    python scripts/make_logo.py

Sources (the designer's masters, never edited by this script):
    assets/logo/lumina.png    1024x1024, transparent: the folder with the
                              return arrow and the orange file
    assets/logo/banner.png    1600x480: logo, "Lumina" and the slogan
                              « Gratuit jusqu'au dernier fichier. »

Outputs:
    lumina.ico                          16..256 px, used by PyInstaller
    app/ui/assets/lumina.png            256 px, window, sidebar and wizard icon
    assets/lumina.png                   256 px, Linux desktop icon (scripts/package.py)
    assets/lumina.icns                  macOS bundle icon (lumina_macos.spec)
    assets/logo/lumina-{64,128,256,512,1024}.png
    docs/assets/logo-128.png            GitHub Pages logo
    docs/assets/banner.png              README header (copy of the master)
    docs/assets/social-preview.png      GitHub social preview (1280x640)
"""

from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "assets" / "logo"
MASTER = LOGO / "lumina.png"
BANNER = LOGO / "banner.png"

ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def icon_image(size: int) -> Image.Image:
    """The logo at ``size`` px, downscaled from the 1024 px master.

    Below 48 px a light unsharp mask keeps the arrow readable.
    """
    img = Image.open(MASTER).convert("RGBA").resize((size, size), Image.LANCZOS)
    if size < 48:
        img = img.filter(ImageFilter.UnsharpMask(radius=0.6, percent=60, threshold=0))
    return img


def write_ico(path: Path) -> None:
    frames = [icon_image(s) for s in ICO_SIZES]
    # Pillow writes one entry per size, each from the frame of that size.
    frames[-1].save(
        path, format="ICO", sizes=[(s, s) for s in ICO_SIZES], append_images=frames[:-1]
    )


def _content_box(img: Image.Image, x0: int, x1: int) -> tuple[int, int, int, int]:
    """Bounding box of the non-white pixels between columns x0 and x1."""
    part = img.crop((x0, 0, x1, img.height)).convert("L").point(lambda v: 255 if v < 250 else 0)
    left, top, right, bottom = part.getbbox()
    return left + x0, top, right + x0, bottom


def social_preview(w: int = 1280, h: int = 640) -> Image.Image:
    """The banner recomposed for GitHub's 2:1 preview.

    The logo and the two lines of text keep their proportions and sit on the
    left, centred; the light-blue folders stay anchored to the bottom-right
    corner, as on the banner.
    """
    src = Image.open(BANNER).convert("RGB")
    out = Image.new("RGB", (w, h), src.getpixel((4, 4)))

    left, top, _, _ = _content_box(src, 1050, src.width)
    folders = src.crop((left, top, src.width, src.height))
    out.paste(folders, (w - folders.width, h - folders.height))

    brand = src.crop(_content_box(src, 0, 1050))
    scale = 0.82
    brand = brand.resize((round(brand.width * scale), round(brand.height * scale)), Image.LANCZOS)
    out.paste(brand, (round(w * 0.06), (h - brand.height) // 2))
    return out


def main() -> int:
    (ROOT / "app" / "ui" / "assets").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs" / "assets").mkdir(parents=True, exist_ok=True)

    write_ico(ROOT / "lumina.ico")
    icon_image(256).save(ROOT / "app" / "ui" / "assets" / "lumina.png", optimize=True)
    icon_image(256).save(ROOT / "assets" / "lumina.png", optimize=True)
    for size in (64, 128, 256, 512, 1024):
        icon_image(size).save(LOGO / f"lumina-{size}.png", optimize=True)
    icon_image(128).save(ROOT / "docs" / "assets" / "logo-128.png", optimize=True)
    icon_image(1024).save(ROOT / "assets" / "lumina.icns", format="ICNS")
    shutil.copyfile(BANNER, ROOT / "docs" / "assets" / "banner.png")
    social_preview().save(ROOT / "docs" / "assets" / "social-preview.png", optimize=True)
    print("logo files written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
