"""Apply Lumina's look to the whole application.

    from app.ui.theme import apply_theme
    apply_theme(app)

Uses Qt's Fusion style (the same widgets on Windows, macOS and Linux), a
light QPalette, the system UI font, and ``styles.qss``. The stylesheet names
colours as ``@TOKEN`` (from ``palette.py``) and images as ``@IMG_NAME``; the
images are drawn by ``glyphs.py`` into a cache folder at start-up.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from PyQt6.QtGui import QColor, QFont, QPalette
from PyQt6.QtWidgets import QApplication

from app.ui import palette
from app.ui.glyphs import glyph

QSS_PATH = Path(__file__).resolve().parent / "styles.qss"

# Images the stylesheet refers to: name -> (glyph, colour, size)
_IMAGES = {
    "CHECK": ("check", "#FFFFFF", 14),
    "CHEVRON": ("chevron-down", palette.SUB, 14),
    "CHEVRON_DISABLED": ("chevron-down", "#A3AAB5", 14),
    "UP": ("chevron-up", palette.SUB, 12),
    "DOWN": ("chevron-down", palette.SUB, 12),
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
    paths: dict[str, str] = {}
    try:
        folder = _image_dir()
        for key, (name, color, size) in _IMAGES.items():
            path = folder / f"{key.lower()}.png"
            tmp = folder / f"{key.lower()}.{os.getpid()}.tmp"
            glyph(name, color, size, 2.0).save(str(tmp), "PNG")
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


def light_palette() -> QPalette:
    p = QPalette()
    roles = {
        QPalette.ColorRole.Window: palette.BG,
        QPalette.ColorRole.WindowText: palette.TEXT,
        QPalette.ColorRole.Base: palette.SURFACE,
        QPalette.ColorRole.AlternateBase: palette.SURFACE2,
        QPalette.ColorRole.Text: palette.TEXT,
        QPalette.ColorRole.Button: palette.SURFACE,
        QPalette.ColorRole.ButtonText: palette.TEXT,
        QPalette.ColorRole.Highlight: palette.ACCENT,
        QPalette.ColorRole.HighlightedText: "#FFFFFF",
        QPalette.ColorRole.ToolTipBase: palette.TEXT,
        QPalette.ColorRole.ToolTipText: "#FFFFFF",
        QPalette.ColorRole.PlaceholderText: palette.MUTED,
        QPalette.ColorRole.Link: palette.ACCENT,
        QPalette.ColorRole.Mid: palette.LINE2,
        QPalette.ColorRole.Dark: palette.MUTED,
        QPalette.ColorRole.Light: palette.SURFACE,
    }
    for role, color in roles.items():
        p.setColor(role, QColor(color))
    disabled = QPalette.ColorGroup.Disabled
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        p.setColor(disabled, role, QColor("#98A2B3"))
    return p


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setPalette(light_palette())
    app.setFont(ui_font())
    app.setStyleSheet(stylesheet())
