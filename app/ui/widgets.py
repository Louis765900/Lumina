"""Small building blocks shared by every screen, so they all look alike."""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.ui.glyphs import glyph
from app.ui.palette import (
    ACCENT,
    ACCENT_SOFT,
    ACCENT_SOFT2,
    ERR,
    ERR_BG,
    LINE,
    MUTED,
    OK,
    OK_BG,
    SUB,
    SURFACE,
    TEXT,
    WARN,
    WARN_BG,
)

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
        self.title.setStyleSheet(f"color: {TEXT}; font-size: 21px; font-weight: 600;")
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
    """White rounded panel with a thin border."""

    def __init__(self, parent=None, name: str = "Card", hover: bool = False):
        super().__init__(parent)
        self.setObjectName(name)
        rule = f"QFrame#{name} {{ background-color: {SURFACE}; border: 1px solid {LINE}; border-radius: 8px; }}"
        if hover:
            rule += f"QFrame#{name}:hover {{ border: 1px solid {ACCENT}; }}"
        self.setStyleSheet(rule)


def section_title(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 600;")
    return lbl


def muted(text: str, size: int = 12) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet(f"color: {MUTED}; font-size: {size}px;")
    return lbl


_BADGE = {
    "accent": (ACCENT, ACCENT_SOFT, ACCENT_SOFT2),
    "ok": (OK, OK_BG, "#C7EBD3"),
    "warn": (WARN, WARN_BG, "#F7DDB0"),
    "err": (ERR, ERR_BG, "#F8CFCB"),
    "neutral": (SUB, "#F2F4F7", LINE),
}


def badge(text: str, kind: str = "neutral") -> QLabel:
    fg, bg, border = _BADGE.get(kind, _BADGE["neutral"])
    lbl = QLabel(text)
    lbl.setStyleSheet(
        f"color: {fg}; background-color: {bg}; border: 1px solid {border};"
        "border-radius: 4px; padding: 1px 7px; font-size: 11px; font-weight: 600;"
    )
    return lbl


def icon_tile(name: str, size: int = 40, color: str = ACCENT, bg: str = ACCENT_SOFT) -> QLabel:
    """A glyph centred in a soft rounded square."""
    lbl = QLabel()
    lbl.setFixedSize(size, size)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setPixmap(glyph(name, color, int(size * 0.5)))
    lbl.setStyleSheet(f"background-color: {bg}; border-radius: {size // 4}px;")
    return lbl


class UsageBar(QWidget):
    """Thin rounded capacity bar."""

    def __init__(self, fraction: float, color: str = ACCENT, parent=None):
        super().__init__(parent)
        self._f = max(0.0, min(1.0, fraction))
        self._color = color
        self.setFixedHeight(6)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        r = QRectF(self.rect())
        p.setBrush(QColor("#E7EAEE"))
        p.drawRoundedRect(r, 3, 3)
        if self._f > 0:
            p.setBrush(QColor(self._color))
            p.drawRoundedRect(QRectF(0, 0, max(6.0, r.width() * self._f), r.height()), 3, 3)
        p.end()


def empty_state(icon: str, title: str, detail: str) -> QWidget:
    card = Card(name="EmptyState")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(24, 28, 24, 28)
    lay.setSpacing(8)
    lay.addWidget(icon_tile(icon, 44), alignment=Qt.AlignmentFlag.AlignHCenter)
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
