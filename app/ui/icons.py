"""Lumina's application icon, shared by every window."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PyQt6.QtGui import QIcon, QPixmap

ICON_PATH = Path(__file__).resolve().parent / "assets" / "lumina.png"


@lru_cache(maxsize=1)
def app_icon() -> QIcon:
    """The logo as a QIcon (empty icon if the file is missing)."""
    return QIcon(str(ICON_PATH)) if ICON_PATH.is_file() else QIcon()


def app_pixmap(size: int) -> QPixmap:
    """The logo at ``size`` x ``size`` device-independent pixels."""
    return app_icon().pixmap(size, size)
