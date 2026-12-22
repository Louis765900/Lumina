"""Line icons drawn with QPainter: no image files, no SVG plugin, sharp at
every scale on Windows, macOS and Linux.

    glyph("disk", "#344054", 18)  -> QPixmap

Every icon is drawn on a 24 x 24 grid with round 1.7-unit strokes.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from functools import lru_cache

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen, QPixmap

_Draw = Callable[[QPainter], None]
_DRAWERS: dict[str, _Draw] = {}


def _icon(name: str) -> Callable[[_Draw], _Draw]:
    def register(fn: _Draw) -> _Draw:
        _DRAWERS[name] = fn
        return fn

    return register


def names() -> list[str]:
    return sorted(_DRAWERS)


@lru_cache(maxsize=256)
def glyph(name: str, color: str, size: int = 18, ratio: float | None = None) -> QPixmap:
    """The icon ``name`` in ``color``, ``size`` device-independent pixels wide."""
    if ratio is None:
        app = QGuiApplication.instance()
        screen = QGuiApplication.primaryScreen() if app else None
        ratio = max(2.0, screen.devicePixelRatio()) if screen else 2.0
    px = QPixmap(int(size * ratio), int(size * ratio))
    px.setDevicePixelRatio(ratio)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 24.0, size / 24.0)
    pen = QPen(QColor(color), 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    draw = _DRAWERS.get(name)
    if draw:
        draw(p)
    p.end()
    return px


def _dot(p: QPainter, x: float, y: float, r: float = 1.1) -> None:
    brush = p.pen().color()
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(brush)
    p.drawEllipse(QPointF(x, y), r, r)
    p.restore()


# ── Navigation ────────────────────────────────────────────────────────────────


@_icon("disk")
def _disk(p: QPainter) -> None:
    p.drawRoundedRect(QRectF(3, 6, 18, 12), 2.5, 2.5)
    p.drawLine(QPointF(3, 13.5), QPointF(21, 13.5))
    _dot(p, 17.5, 15.8)
    _dot(p, 14.5, 15.8)


@_icon("sd")
def _sd(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(9, 3)
    path.lineTo(17, 3)
    path.quadTo(19, 3, 19, 5)
    path.lineTo(19, 19)
    path.quadTo(19, 21, 17, 21)
    path.lineTo(7, 21)
    path.quadTo(5, 21, 5, 19)
    path.lineTo(5, 7)
    path.closeSubpath()
    p.drawPath(path)
    for x in (10, 13, 16):
        p.drawLine(QPointF(x, 6), QPointF(x, 9))


@_icon("partitions")
def _partitions(p: QPainter) -> None:
    p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
    p.drawLine(QPointF(12, 12), QPointF(12, 3.5))
    p.drawLine(QPointF(12, 12), QPointF(19.5, 16))


@_icon("pulse")
def _pulse(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(3, 12.5)
    path.lineTo(7, 12.5)
    path.lineTo(9.5, 6)
    path.lineTo(13.5, 19)
    path.lineTo(16, 12.5)
    path.lineTo(21, 12.5)
    p.drawPath(path)


@_icon("tools")
def _tools(p: QPainter) -> None:
    # A wrench, drawn along a diagonal.
    p.save()
    p.translate(12, 12)
    p.rotate(45)
    p.drawRoundedRect(QRectF(-1.8, -2, 3.6, 11.5), 1.8, 1.8)
    head = QPainterPath()
    head.moveTo(-1.8, -2)
    head.lineTo(-1.8, -4.2)
    head.arcTo(QRectF(-5.2, -11.6, 10.4, 10.4), 250, -320)
    head.lineTo(1.8, -2)
    p.drawPath(head)
    p.restore()


@_icon("image")
def _image(p: QPainter) -> None:
    p.drawRoundedRect(QRectF(3.5, 5, 17, 14), 2.5, 2.5)
    path = QPainterPath()
    path.moveTo(4, 17)
    path.lineTo(9.5, 11.5)
    path.lineTo(13, 15)
    path.lineTo(15.5, 12.5)
    path.lineTo(20, 17)
    p.drawPath(path)
    p.drawEllipse(QPointF(15.5, 9), 1.4, 1.4)


@_icon("search")
def _search(p: QPainter) -> None:
    p.drawEllipse(QPointF(10.5, 10.5), 6, 6)
    p.drawLine(QPointF(15, 15), QPointF(20, 20))


@_icon("refresh")
def _refresh(p: QPainter) -> None:
    rect = QRectF(4.5, 4.5, 15, 15)
    p.drawArc(rect, 40 * 16, 280 * 16)
    a = math.radians(40)
    x, y = 12 + 7.5 * math.cos(a), 12 - 7.5 * math.sin(a)
    p.drawLine(QPointF(x, y), QPointF(x + 0.4, y - 4.2))
    p.drawLine(QPointF(x, y), QPointF(x - 4.0, y - 0.6))


@_icon("download")
def _download(p: QPainter) -> None:
    p.drawLine(QPointF(12, 4), QPointF(12, 15))
    p.drawLine(QPointF(7.5, 10.5), QPointF(12, 15))
    p.drawLine(QPointF(16.5, 10.5), QPointF(12, 15))
    p.drawLine(QPointF(5, 19.5), QPointF(19, 19.5))


@_icon("report")
def _report(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(14, 3.5)
    path.lineTo(7, 3.5)
    path.quadTo(5.5, 3.5, 5.5, 5)
    path.lineTo(5.5, 19)
    path.quadTo(5.5, 20.5, 7, 20.5)
    path.lineTo(17, 20.5)
    path.quadTo(18.5, 20.5, 18.5, 19)
    path.lineTo(18.5, 8)
    path.closeSubpath()
    p.drawPath(path)
    p.drawLine(QPointF(9, 12), QPointF(15, 12))
    p.drawLine(QPointF(9, 15.5), QPointF(15, 15.5))


@_icon("usb")
def _usb(p: QPainter) -> None:
    p.drawRoundedRect(QRectF(7, 9, 10, 12), 2, 2)
    p.drawRect(QRectF(9, 3.5, 6, 5.5))
    p.drawLine(QPointF(11, 6), QPointF(11, 6.6))
    p.drawLine(QPointF(13, 6), QPointF(13, 6.6))


@_icon("shield")
def _shield(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(12, 3)
    path.lineTo(19.5, 6)
    path.lineTo(19.5, 11.5)
    path.cubicTo(19.5, 16, 16, 19.5, 12, 21)
    path.cubicTo(8, 19.5, 4.5, 16, 4.5, 11.5)
    path.lineTo(4.5, 6)
    path.closeSubpath()
    p.drawPath(path)


@_icon("check")
def _check(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(5.5, 12.5)
    path.lineTo(10, 17)
    path.lineTo(18.5, 7.5)
    p.drawPath(path)


@_icon("chevron-down")
def _chevron_down(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(7, 10)
    path.lineTo(12, 15)
    path.lineTo(17, 10)
    p.drawPath(path)


@_icon("chevron-up")
def _chevron_up(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(7, 14)
    path.lineTo(12, 9)
    path.lineTo(17, 14)
    p.drawPath(path)


@_icon("chevron-right")
def _chevron_right(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(10, 7)
    path.lineTo(15, 12)
    path.lineTo(10, 17)
    p.drawPath(path)


@_icon("close")
def _close(p: QPainter) -> None:
    p.drawLine(QPointF(7, 7), QPointF(17, 17))
    p.drawLine(QPointF(17, 7), QPointF(7, 17))


# ── File kinds ────────────────────────────────────────────────────────────────


@_icon("video")
def _video(p: QPainter) -> None:
    p.drawRoundedRect(QRectF(3, 6.5, 13, 11), 2.5, 2.5)
    path = QPainterPath()
    path.moveTo(16, 10.5)
    path.lineTo(21, 7.5)
    path.lineTo(21, 16.5)
    path.lineTo(16, 13.5)
    p.drawPath(path)


@_icon("audio")
def _audio(p: QPainter) -> None:
    p.drawLine(QPointF(9, 17), QPointF(9, 5.5))
    p.drawLine(QPointF(9, 5.5), QPointF(19, 3.8))
    p.drawLine(QPointF(19, 3.8), QPointF(19, 15))
    p.drawEllipse(QPointF(6.6, 17.2), 2.4, 2.1)
    p.drawEllipse(QPointF(16.6, 15.2), 2.4, 2.1)


@_icon("archive")
def _archive(p: QPainter) -> None:
    p.drawRoundedRect(QRectF(3.5, 4.5, 17, 4.5), 1.5, 1.5)
    p.drawRoundedRect(QRectF(5, 9, 14, 11), 1.5, 1.5)
    p.drawLine(QPointF(10, 12.5), QPointF(14, 12.5))


@_icon("file")
def _file(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(13.5, 3.5)
    path.lineTo(7, 3.5)
    path.quadTo(5.5, 3.5, 5.5, 5)
    path.lineTo(5.5, 19)
    path.quadTo(5.5, 20.5, 7, 20.5)
    path.lineTo(17, 20.5)
    path.quadTo(18.5, 20.5, 18.5, 19)
    path.lineTo(18.5, 8.5)
    path.closeSubpath()
    p.drawPath(path)
    p.drawLine(QPointF(13.5, 3.5), QPointF(13.5, 8.5))
    p.drawLine(QPointF(13.5, 8.5), QPointF(18.5, 8.5))


@_icon("pause")
def _pause(p: QPainter) -> None:
    p.drawLine(QPointF(9, 6), QPointF(9, 18))
    p.drawLine(QPointF(15, 6), QPointF(15, 18))


@_icon("play")
def _play(p: QPainter) -> None:
    path = QPainterPath()
    path.moveTo(8, 5.5)
    path.lineTo(18.5, 12)
    path.lineTo(8, 18.5)
    path.closeSubpath()
    p.drawPath(path)


@_icon("help")
def _help(p: QPainter) -> None:
    p.drawEllipse(QPointF(12, 12), 9, 9)
    path = QPainterPath()
    path.moveTo(9.3, 9.6)
    path.cubicTo(9.3, 6.2, 14.9, 6.2, 14.9, 9.6)
    path.cubicTo(14.9, 11.8, 12, 11.9, 12, 14.2)
    p.drawPath(path)
    _dot(p, 12, 17, 1.15)


@_icon("settings")
def _settings(p: QPainter) -> None:
    # A control knob: graduated ring, the knob, its index line.
    p.drawEllipse(QPointF(12, 12), 5.6, 5.6)
    p.drawLine(QPointF(12, 12), QPointF(14.6, 8.9))
    for k in range(7):
        ang = math.radians(225 - k * 45)
        p.drawLine(
            QPointF(12 + math.cos(ang) * 8.4, 12 - math.sin(ang) * 8.4),
            QPointF(12 + math.cos(ang) * 10.0, 12 - math.sin(ang) * 10.0),
        )


@_icon("stop")
def _stop(p: QPainter) -> None:
    p.drawRoundedRect(QRectF(6.5, 6.5, 11, 11), 1.5, 1.5)
