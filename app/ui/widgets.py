"""Small building blocks shared by every screen, so they all look alike.

Titanium look: machined plates (``Card``), engraved section labels, keycap
icon tiles, lamp-row capacity bars. Colours come from ``palette.py``.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.ui.glyphs import glyph
from app.ui.palette import (
    ACCENT,
    ACCENT_SOFT,
    ACCENT_SOFT2,
    ACCENT_TEXT,
    BTN_BOTTOM,
    BTN_EDGE,
    BTN_SHADOW,
    BTN_TOP,
    ERR,
    ERR_BG,
    ERR_LINE,
    LED_ERR,
    LED_WARN,
    LINE,
    LINE2,
    MUTED,
    NEUTRAL_BG,
    OK,
    OK_BG,
    OK_LINE,
    SUB,
    TEXT,
    WARN,
    WARN_BG,
    WARN_LINE,
)
from app.ui.titanium import SegmentedBar, plate_qss

PAGE_MARGIN = 28


class PageHeader(QWidget):
    """Title and subtitle at the top of a screen, actions on the right."""

    def __init__(self, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(PAGE_MARGIN, 22, PAGE_MARGIN, 14)
        row.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(3)
        self.title = QLabel(title)
        self.title.setStyleSheet(f"color: {TEXT}; font-size: 21px; font-weight: 700;")
        col.addWidget(self.title)
        self.subtitle = QLabel(subtitle)
        self.subtitle.setWordWrap(True)  # long subtitles wrap on narrow windows
        self.subtitle.setStyleSheet(f"color: {SUB}; font-size: 13px;")
        self.subtitle.setVisible(bool(subtitle))
        col.addWidget(self.subtitle)
        row.addLayout(col, stretch=1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        row.addLayout(self.actions)

    def set_subtitle(self, text: str) -> None:
        self.subtitle.setText(text)
        self.subtitle.setVisible(bool(text))

    def add_action(self, widget: QWidget) -> QWidget:
        self.actions.addWidget(widget, alignment=Qt.AlignmentFlag.AlignVCenter)
        return widget


class Card(QFrame):
    """A machined plate: satin gradient, light top edge, small radius."""

    def __init__(self, parent=None, name: str = "Card", hover: bool = False):
        super().__init__(parent)
        self.setObjectName(name)
        self.setStyleSheet(plate_qss(name, hover=hover))


def section_title(text: str) -> QLabel:
    """A section label with an orange index mark, like a panel legend."""
    lbl = QLabel(text)
    lbl.setStyleSheet(
        f"color: {TEXT}; font-size: 14px; font-weight: 700;"
        f" border-left: 3px solid {ACCENT}; padding-left: 8px;"
    )
    return lbl


def muted(text: str, size: int = 12) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet(f"color: {MUTED}; font-size: {size}px;")
    return lbl


_BADGE = {
    "accent": (ACCENT_TEXT, ACCENT_SOFT, ACCENT_SOFT2),
    "ok": (OK, OK_BG, OK_LINE),
    "warn": (WARN, WARN_BG, WARN_LINE),
    "err": (ERR, ERR_BG, ERR_LINE),
    "neutral": (SUB, NEUTRAL_BG, LINE2),
}


def badge(text: str, kind: str = "neutral") -> QLabel:
    fg, bg, border = _BADGE.get(kind, _BADGE["neutral"])
    lbl = QLabel(text)
    lbl.setStyleSheet(
        f"color: {fg}; background-color: {bg}; border: 1px solid {border};"
        "border-radius: 2px; padding: 1px 6px; font-size: 11px; font-weight: 700;"
    )
    return lbl


def icon_tile(name: str, size: int = 40, color: str = ACCENT, bg: str | None = None) -> QLabel:
    """A glyph on a keycap: satin cap with a darker lower edge. ``bg`` gives a
    flat tinted tile instead (status banners)."""
    lbl = QLabel()
    lbl.setFixedSize(size, size)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setPixmap(glyph(name, color, int(size * 0.5)))
    if bg:
        lbl.setStyleSheet(f"background-color: {bg}; border: 1px solid {LINE}; border-radius: 4px;")
    else:
        lbl.setStyleSheet(
            "background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
            f" stop:0 {BTN_TOP}, stop:1 {BTN_BOTTOM});"
            f" border: 1px solid {BTN_EDGE}; border-bottom: 2px solid {BTN_SHADOW};"
            " border-radius: 5px;"
        )
    return lbl


class UsageBar(SegmentedBar):
    """Capacity as a row of lamps: orange, amber past 75 %, red past 90 %
    (unless a colour is given)."""

    def __init__(self, fraction: float, color: str | None = None, parent=None):
        f = max(0.0, min(1.0, fraction))
        if color is None or color in (ERR, WARN):
            color = LED_ERR if f > 0.9 else (LED_WARN if f > 0.75 else ACCENT)
        super().__init__(f, color, 8, parent)


def empty_state(icon: str, title: str, detail: str, busy: bool = False) -> QWidget:
    """A centred message; ``busy`` shows a spinner (work with no known end)."""
    from app.ui.titanium import Spinner

    card = Card(name="EmptyState")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(24, 28, 24, 28)
    lay.setSpacing(8)
    top = Spinner(32) if busy else icon_tile(icon, 44)
    lay.addWidget(top, alignment=Qt.AlignmentFlag.AlignHCenter)
    t = QLabel(title)
    t.setAlignment(Qt.AlignmentFlag.AlignCenter)
    t.setStyleSheet(f"color: {TEXT}; font-size: 15px; font-weight: 600;")
    lay.addWidget(t)
    d = QLabel(detail)
    d.setWordWrap(True)
    d.setAlignment(Qt.AlignmentFlag.AlignCenter)
    d.setStyleSheet(f"color: {SUB}; font-size: 13px;")
    lay.addWidget(d)
    return card
