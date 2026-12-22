"""Apply Lumina's look to the whole application.

    from app.ui.theme import apply_theme
    apply_theme(app)

Uses Qt's Fusion style (the same widgets on Windows, macOS and Linux), a
QPalette built from the current theme (light "Aluminium" or dark "Graphite",
see ``palette.py``), the system UI font, the bundled seven-segment font for
instrument figures, and ``styles.qss``. The stylesheet names
colours as ``@TOKEN`` (from ``palette.py``) and images as ``@IMG_NAME``; the
images are drawn by ``glyphs.py`` into a cache folder at start-up.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from PyQt6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PyQt6.QtWidgets import QApplication

from app.ui import palette
from app.ui.glyphs import glyph

QSS_PATH = Path(__file__).resolve().parent / "styles.qss"
FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"

# Images the stylesheet refers to: name -> (glyph, colour, size); "led:" ones
# are lamps drawn by titanium.paint_led.
_IMAGES = {
    "CHECK": ("check", palette.ACCENT_ON, 14),
    "CHEVRON": ("chevron-down", palette.SUB, 14),
    "CHEVRON_DISABLED": ("chevron-down", palette.DISABLED, 14),
    "UP": ("chevron-up", palette.SUB, 12),
    "DOWN": ("chevron-down", palette.SUB, 12),
    "LED_ON": ("led:accent", "", 14),
    "LED_OFF": ("led:off", "", 14),
}


def _image_dir() -> Path:
    # One folder per user, reused by every launch (not one per process, which
    # would leave a folder behind each time).
    user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    folder = Path(tempfile.gettempdir()) / f"lumina-ui-{re.sub(r'[^A-Za-z0-9_-]', '_', user)}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _write_images() -> dict[str, str]:
    """Draw the stylesheet's images; an unwritable temp folder only costs the
    checkmark and chevrons, never the start-up."""
    from app.ui.titanium import led_pixmap

    paths: dict[str, str] = {}
    try:
        folder = _image_dir()
        for key, (name, color, size) in _IMAGES.items():
            # The theme is part of the name: two Luminas with different themes
            # never overwrite each other's images.
            path = folder / f"{palette.THEME}-{key.lower()}.png"
            tmp = folder / f"{palette.THEME}-{key.lower()}.{os.getpid()}.tmp"
            if name.startswith("led:"):
                pixmap = led_pixmap(name[4:], size, 2.0)
            else:
                pixmap = glyph(name, color, size, 2.0)
            pixmap.save(str(tmp), "PNG")
            os.replace(tmp, path)
            paths[key] = path.as_posix()
    except OSError:
        pass
    return paths


def stylesheet() -> str:
    """styles.qss with its @TOKENs replaced."""
    try:
        text = QSS_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""
    images = _write_images()

    def sub(match: re.Match[str]) -> str:
        token = match.group(1)
        if token.startswith("IMG_"):
            return images.get(token[4:], "")
        value = getattr(palette, token, None)
        return str(value) if value is not None else match.group(0)

    return re.sub(r"@([A-Z][A-Z0-9_]*)", sub, text)


def ui_font(point_size: float = 9.5) -> QFont:
    font = QFont()
    font.setFamilies(palette.FONT_FAMILIES)
    font.setPointSizeF(point_size)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return font


def load_fonts() -> list[str]:
    """Register the bundled fonts (seven-segment digits); returns families."""
    families: list[str] = []
    for path in sorted(FONT_DIR.glob("*.ttf")):
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id >= 0:
            families.extend(QFontDatabase.applicationFontFamilies(font_id))
    return families


def qt_palette() -> QPalette:
    p = QPalette()
    roles = {
        QPalette.ColorRole.Window: palette.BG,
        QPalette.ColorRole.WindowText: palette.TEXT,
        QPalette.ColorRole.Base: palette.SURFACE,
        QPalette.ColorRole.AlternateBase: palette.SURFACE2,
        QPalette.ColorRole.Text: palette.TEXT,
        QPalette.ColorRole.Button: palette.BTN_BOTTOM,
        QPalette.ColorRole.ButtonText: palette.TEXT,
        QPalette.ColorRole.Highlight: palette.ACCENT,
        QPalette.ColorRole.HighlightedText: palette.ACCENT_ON,
        QPalette.ColorRole.ToolTipBase: palette.TOOLTIP_BG,
        QPalette.ColorRole.ToolTipText: palette.TOOLTIP_TEXT,
        QPalette.ColorRole.PlaceholderText: palette.MUTED,
        QPalette.ColorRole.Link: palette.ACCENT_TEXT,
        QPalette.ColorRole.Mid: palette.LINE2,
        QPalette.ColorRole.Dark: palette.MUTED,
        QPalette.ColorRole.Light: palette.SURFACE,
        QPalette.ColorRole.Shadow: palette.BTN_SHADOW,
        QPalette.ColorRole.BrightText: palette.ACCENT_ON,
    }
    for role, color in roles.items():
        p.setColor(role, QColor(color))
    disabled = QPalette.ColorGroup.Disabled
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        p.setColor(disabled, role, QColor(palette.DISABLED))
    return p


light_palette = qt_palette  # former name


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    load_fonts()
    app.setPalette(qt_palette())
    app.setFont(ui_font())
    app.setStyleSheet(stylesheet())
