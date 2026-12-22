"""Titanium — Lumina's hardware-style controls, drawn with QPainter.

Native PyQt6 versions of the ideas picked during the design research (see
``docs/design/README.md`` for the sources and their MIT/OFL licences). They
read their colours from ``palette.py``, so they follow the light and the dark
theme, take keyboard focus, and skip their animations when the system (or
the ``reduce_motion`` setting) asks for less motion.

    Led             a status lamp: ok / warn / err / accent / off, optional blink
    led_icon()      an icon whose lamp lights when a checkable button is checked
    ToggleSwitch    a physical slide switch with a green lamp (replaces QCheckBox
                    for options; same API: setChecked, isChecked, toggled)
    RingGauge       a graduated dial for a real percentage (never animated alone)
    SegmentedBar    a row of lamps for a fraction (progress, disk usage)
    SegmentedControl  a row of keys in a recessed slot, one pressed at a time
    Spinner         a 12-bar busy indicator for work without a known end
    keycap()        a small key label for a keyboard shortcut ("F1")
"""

from __future__ import annotations

import math

from PyQt6.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QConicalGradient,
    QFont,
    QFontMetricsF,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import QAbstractButton, QLabel, QSizePolicy, QWidget

from app.ui import palette as pal
from app.ui.system_prefs import reduced_motion

# ── Helpers ───────────────────────────────────────────────────────────────────


def _c(hex_color: str, alpha: int = 255) -> QColor:
    c = QColor(hex_color)
    c.setAlpha(alpha)
    return c


def _mix(a: str, b: str, t: float) -> QColor:
    ca, cb = QColor(a), QColor(b)
    return QColor(
        round(ca.red() + (cb.red() - ca.red()) * t),
        round(ca.green() + (cb.green() - ca.green()) * t),
        round(ca.blue() + (cb.blue() - ca.blue()) * t),
    )


def is_keyboard_focus(event) -> bool:
    """True when focus came from Tab/Shift+Tab or a shortcut (show a ring)."""
    return event.reason() in (
        Qt.FocusReason.TabFocusReason,
        Qt.FocusReason.BacktabFocusReason,
        Qt.FocusReason.ShortcutFocusReason,
    )


def motion_ms(ms: int) -> int:
    """Duration of an animation, 0 when motion should be reduced."""
    return 0 if reduced_motion() else ms


def segment_font(pixel_size: float) -> QFont:
    """The seven-segment face for instrument figures (bundled DSEG7)."""
    font = QFont()
    font.setFamilies([pal.SEGMENT_FAMILY, *pal.MONO_FAMILIES])
    font.setPixelSize(max(1, round(pixel_size)))
    font.setBold(True)
    return font


def mono_font(pixel_size: float, bold: bool = False) -> QFont:
    font = QFont()
    font.setFamilies(pal.MONO_FAMILIES)
    font.setPixelSize(max(1, round(pixel_size)))
    font.setBold(bold)
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


LED_COLORS = {
    "ok": pal.LED_OK,
    "warn": pal.LED_WARN,
    "err": pal.LED_ERR,
    "accent": pal.ACCENT,
}


def paint_led(p: QPainter, rect: QRectF, state: str, glow: bool = True) -> None:
    """A lamp in ``rect`` (bezel included). ``state`` "off" draws it dark."""
    color = LED_COLORS.get(state)
    lit = color is not None
    c = rect.center()
    r = min(rect.width(), rect.height()) / 2
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    if lit and glow:
        halo = QRadialGradient(c, r)
        halo.setColorAt(0.35, _c(color, 120))
        halo.setColorAt(1.0, _c(color, 0))
        p.setBrush(halo)
        p.drawEllipse(c, r, r)
    lens_r = r * (0.56 if glow else 0.86)
    # Bezel: a dark ring the lamp sits in.
    p.setBrush(_c("#0B0B0C", 200 if pal.IS_DARK else 140))
    p.drawEllipse(c, lens_r + 1.2, lens_r + 1.2)
    lens = QRadialGradient(QPointF(c.x() - lens_r * 0.3, c.y() - lens_r * 0.35), lens_r * 1.4)
    if lit:
        lens.setColorAt(0.0, _mix(color, "#FFFFFF", 0.65))
        lens.setColorAt(0.45, QColor(color))
        lens.setColorAt(1.0, _mix(color, "#000000", 0.35))
    else:
        lens.setColorAt(0.0, _mix(pal.LED_OFF, "#FFFFFF", 0.25))
        lens.setColorAt(1.0, _mix(pal.LED_OFF, "#000000", 0.45))
    p.setBrush(lens)
    p.drawEllipse(c, lens_r, lens_r)
    p.restore()


def led_pixmap(state: str, size: int = 12, ratio: float = 2.0) -> QPixmap:
    px = QPixmap(round(size * ratio), round(size * ratio))
    px.setDevicePixelRatio(ratio)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    paint_led(p, QRectF(0, 0, size, size), state)
    p.end()
    return px


def led_icon(on_state: str = "accent", size: int = 14) -> QIcon:
    """Icon for a checkable button: dark lamp, lit when the button is checked."""
    icon = QIcon()
    icon.addPixmap(led_pixmap("off", size), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(led_pixmap(on_state, size), QIcon.Mode.Normal, QIcon.State.On)
    icon.addPixmap(led_pixmap("off", size), QIcon.Mode.Disabled, QIcon.State.Off)
    return icon


# ── LED ───────────────────────────────────────────────────────────────────────


_LED_WORDS = {"ok": "vert", "warn": "orange", "err": "rouge", "accent": "orange", "off": "éteint"}


class Led(QWidget):
    """A status lamp. Blinking stops (steady light) when motion is reduced."""

    def __init__(self, state: str = "off", size: int = 12, parent=None):
        super().__init__(parent)
        self._state = state
        self._blink = False
        self._phase = True
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.setInterval(600)
        self._timer.timeout.connect(self._tick)
        self.setAccessibleName("Témoin")
        self._describe()

    def state(self) -> str:
        return self._state

    def set_state(self, state: str, blink: bool = False) -> None:
        self._state = state
        self._blink = blink and not reduced_motion()
        self._phase = True
        if self._blink:
            self._timer.start()
        else:
            self._timer.stop()
        self._describe()
        self.update()

    def _describe(self) -> None:
        word = _LED_WORDS.get(self._state, self._state)
        self.setAccessibleDescription(f"Témoin {word}")

    def _tick(self) -> None:
        self._phase = not self._phase
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        paint_led(p, QRectF(self.rect()), self._state if self._phase else "off")
        p.end()


# ── Toggle switch ─────────────────────────────────────────────────────────────


class ToggleSwitch(QAbstractButton):
    """A slide switch: graphite knob in a recessed track, a lamp that lights
    green when the option is on. Inspired by Uiverse "spicy-kangaroo-63"
    (JaydipPrajapati1910, MIT). Space toggles it; the label is clickable."""

    TRACK_W, TRACK_H, LED = 50, 26, 12
    GAP, LABEL_GAP = 6, 10

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setText(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._pos = 0.0
        self._kbd_focus = False
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._animate)
        self.setAccessibleName(text)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setAccessibleName(text)
        self.updateGeometry()

    def setChecked(self, on: bool) -> None:
        super().setChecked(on)
        if self._anim.state() != QVariantAnimation.State.Running:
            self._pos = 1.0 if on else 0.0
            self.update()

    def _on_anim(self, value) -> None:
        self._pos = float(value)
        self.update()

    def _animate(self, on: bool) -> None:
        end = 1.0 if on else 0.0
        duration = motion_ms(150)
        if duration == 0 or not self.isVisible():
            self._anim.stop()
            self._pos = end
            self.update()
            return
        self._anim.stop()
        self._anim.setDuration(duration)
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(end)
        self._anim.start()

    def sizeHint(self) -> QSize:
        w = self.TRACK_W + self.GAP + self.LED + 4
        if self.text():
            w += (
                self.LABEL_GAP
                + round(QFontMetricsF(self.font()).horizontalAdvance(self.text()))
                + 2
            )
        return QSize(w, self.TRACK_H + 6)

    def minimumSizeHint(self) -> QSize:
        return QSize(self.TRACK_W + self.GAP + self.LED + 4, self.TRACK_H + 6)

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def focusInEvent(self, e):
        self._kbd_focus = is_keyboard_focus(e)
        super().focusInEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.45)
        y0 = (self.height() - self.TRACK_H) / 2
        track = QRectF(2, y0, self.TRACK_W, self.TRACK_H)
        radius = self.TRACK_H / 2

        # Recessed track: well colour, shade at the top, light at the bottom edge.
        p.setPen(QPen(_c(pal.BTN_EDGE), 1))
        p.setBrush(_c(pal.WELL))
        p.drawRoundedRect(track, radius, radius)
        shade = QLinearGradient(track.topLeft(), track.bottomLeft())
        shade.setColorAt(0.0, _c(pal.WELL_SHADE, 150))
        shade.setColorAt(0.45, _c(pal.WELL_SHADE, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shade)
        p.drawRoundedRect(track.adjusted(1, 1, -1, -1), radius - 1, radius - 1)
        # The uncovered part glows orange behind the knob when the switch is on.
        if self._pos > 0.02:
            glow = QRectF(
                track.left() + 3,
                track.top() + 3,
                (track.width() - 6) * self._pos,
                track.height() - 6,
            )
            p.setBrush(_c(pal.ACCENT, round(70 + 130 * self._pos)))
            p.drawRoundedRect(glow, radius - 3, radius - 3)

        # Knob: graphite, satin top, two grip ridges.
        kw = self.TRACK_H + 4
        kx = track.left() + 2 + (track.width() - kw - 4) * self._pos
        knob = QRectF(kx, track.top() + 2, kw, track.height() - 4)
        kr = knob.height() / 2
        body = QLinearGradient(knob.topLeft(), knob.bottomLeft())
        hover = self.underMouse() and self.isEnabled()
        body.setColorAt(0.0, QColor("#5C5C5F" if hover else "#525255"))
        body.setColorAt(1.0, QColor("#2A2A2C"))
        p.setPen(QPen(QColor("#151516"), 1))
        p.setBrush(body)
        p.drawRoundedRect(knob, kr, kr)
        p.setPen(QPen(_c("#FFFFFF", 38), 1))
        p.drawLine(
            QPointF(knob.left() + kr * 0.7, knob.top() + 1.5),
            QPointF(knob.right() - kr * 0.7, knob.top() + 1.5),
        )
        cx = knob.center().x()
        for dx in (-3.0, 0.0, 3.0):
            p.setPen(QPen(_c("#000000", 150), 1))
            p.drawLine(QPointF(cx + dx, knob.top() + 6), QPointF(cx + dx, knob.bottom() - 6))
            p.setPen(QPen(_c("#FFFFFF", 30), 1))
            p.drawLine(
                QPointF(cx + dx + 1, knob.top() + 6), QPointF(cx + dx + 1, knob.bottom() - 6)
            )

        # Lamp to the right of the track.
        led = QRectF(track.right() + self.GAP, (self.height() - self.LED) / 2, self.LED, self.LED)
        paint_led(p, led, "ok" if self.isChecked() else "off")

        # Focus ring for keyboard users.
        if self.hasFocus() and self._kbd_focus:
            p.setPen(QPen(_c(pal.ACCENT), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(track.adjusted(-2, -2, 2, 2), radius + 2, radius + 2)

        if self.text():
            p.setPen(_c(pal.TEXT if self.isEnabled() else pal.DISABLED))
            p.setFont(self.font())
            x = led.right() + self.LABEL_GAP
            p.drawText(
                QRectF(x, 0, self.width() - x, self.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self.text(),
            )
        p.end()


# ── Ring gauge ────────────────────────────────────────────────────────────────


class RingGauge(QWidget):
    """A graduated dial over 270°. Each of the 50 graduations lights up as the
    real value passes it, a thin arc shows the exact value, the figure is in
    seven segments. ``set_value(None)`` shows "--" (value unknown): the gauge
    never moves by itself. Ideas from Mantine RingProgress (MIT) and the
    Uiverse dial "silly-sheep-7" (Subaashbala, MIT)."""

    TICKS = 50
    SWEEP = 270.0
    START = 225.0  # degrees, counter-clockwise from 3 o'clock (Qt convention)

    def __init__(self, size: int = 152, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._value: float | None = 0.0
        self._state = "run"  # run / pause / done / error
        self._caption = ""
        self.setAccessibleName("Progression")

    def value(self) -> float | None:
        return self._value

    def set_value(self, value: float | None) -> None:
        self._value = None if value is None else max(0.0, min(100.0, float(value)))
        text = "inconnue" if self._value is None else f"{self._value:.0f} %"
        self.setAccessibleDescription(f"Progression {text}")
        self.update()

    def set_state(self, state: str) -> None:
        self._state = state
        self.update()

    def set_caption(self, text: str) -> None:
        self._caption = text
        self.update()

    def _color(self) -> str:
        return {"pause": pal.LED_WARN, "done": pal.LED_OK, "error": pal.LED_ERR}.get(
            self._state, pal.ACCENT
        )

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height())
        c = QPointF(self.width() / 2, self.height() / 2)
        rad = side / 2 - 1

        # Bezel: brushed titanium ring (conical gradient), then the dial face.
        cone = QConicalGradient(c, 90)
        light, dark = ("#F7F7F5", "#A9A9A6") if not pal.IS_DARK else ("#5A5A5E", "#202022")
        for t, col in ((0, light), (0.25, dark), (0.5, light), (0.75, dark), (1, light)):
            cone.setColorAt(t, QColor(col))
        p.setPen(QPen(_c(pal.BTN_EDGE), 1))
        p.setBrush(cone)
        p.drawEllipse(c, rad, rad)
        face_r = rad - side * 0.055
        face = QRadialGradient(QPointF(c.x(), c.y() - face_r * 0.4), face_r * 1.5)
        face.setColorAt(0, QColor(pal.SURFACE))
        face.setColorAt(1, QColor(pal.SURFACE2))
        p.setPen(QPen(_c(pal.WELL_SHADE, 160), 1))
        p.setBrush(face)
        p.drawEllipse(c, face_r, face_r)

        # Graduations: lit up to the value.
        value = self._value or 0.0
        lit_color = _c(self._color())
        dim_color = _c(pal.LINE2)
        outer = face_r - side * 0.035
        for i in range(self.TICKS + 1):
            frac = i / self.TICKS
            ang = math.radians(self.START - self.SWEEP * frac)
            major = i % 5 == 0
            inner = outer - side * (0.085 if major else 0.05)
            lit = self._value is not None and frac * 100 <= value + 1e-6 and value > 0
            p.setPen(
                QPen(
                    lit_color if lit else dim_color,
                    side * (0.018 if major else 0.011),
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            p.drawLine(
                QPointF(c.x() + math.cos(ang) * inner, c.y() - math.sin(ang) * inner),
                QPointF(c.x() + math.cos(ang) * outer, c.y() - math.sin(ang) * outer),
            )

        # Exact value on a thin inner arc.
        arc_r = outer - side * 0.125
        arc = QRectF(c.x() - arc_r, c.y() - arc_r, arc_r * 2, arc_r * 2)
        p.setPen(QPen(_c(pal.TRACK), side * 0.02, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc, round(self.START * 16), round(-self.SWEEP * 16))
        if self._value:
            p.setPen(QPen(lit_color, side * 0.02, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(arc, round(self.START * 16), round(-self.SWEEP * value / 100 * 16))

        # Figure in seven segments, unit and caption.
        figure = "--" if self._value is None else f"{value:.0f}"
        p.setPen(_c(pal.TEXT))
        font = segment_font(side * 0.2)
        p.setFont(font)
        fm = QFontMetricsF(font)
        fw = fm.horizontalAdvance(figure)
        unit_font = QFont(self.font())
        unit_font.setPixelSize(max(9, round(side * 0.085)))
        unit_font.setBold(True)
        uw = QFontMetricsF(unit_font).horizontalAdvance("%")
        x = c.x() - (fw + uw + 3) / 2
        base = c.y() + fm.ascent() * 0.38
        p.drawText(QPointF(x, base), figure)
        p.setFont(unit_font)
        p.setPen(_c(pal.SUB))
        p.drawText(QPointF(x + fw + 3, base), "%")
        if self._caption:
            cap = QFont(self.font())
            cap.setPixelSize(max(9, round(side * 0.068)))
            cap.setBold(True)
            cap.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
            p.setFont(cap)
            p.setPen(_c(pal.ACCENT_TEXT if self._state == "run" else pal.SUB))
            p.drawText(
                QRectF(0, c.y() + side * 0.17, self.width(), side * 0.12),
                Qt.AlignmentFlag.AlignCenter,
                self._caption.upper(),
            )
        p.end()


# ── Segmented bar ─────────────────────────────────────────────────────────────


class SegmentedBar(QWidget):
    """A row of small lamps lit in proportion to ``fraction`` (0..1). Idea from
    the Uiverse loader "tasty-puma-74" (NlghtM4re, MIT)."""

    SEG, GAP = 5, 2

    def __init__(
        self, fraction: float = 0.0, color: str | None = None, height: int = 8, parent=None
    ):
        super().__init__(parent)
        self._f = 0.0
        self._color = color or pal.ACCENT
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Jauge")
        self.set_fraction(fraction)

    def fraction(self) -> float:
        return self._f

    def set_fraction(self, fraction: float) -> None:
        self._f = max(0.0, min(1.0, float(fraction)))
        self.setAccessibleDescription(f"{self._f * 100:.0f} %")
        self.update()

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        h = self.height()
        n = max(1, int((self.width() + self.GAP) // (self.SEG + self.GAP)))
        seg = (self.width() - self.GAP * (n - 1)) / n
        lit = round(self._f * n)
        if self._f > 0 and lit == 0:
            lit = 1
        on = _c(self._color)
        top = _mix(self._color, "#FFFFFF", 0.35)
        off = _c(pal.TRACK)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n):
            r = QRectF(i * (seg + self.GAP), 0, seg, h)
            if i < lit:
                g = QLinearGradient(r.topLeft(), r.bottomLeft())
                g.setColorAt(0, top)
                g.setColorAt(1, on)
                p.setBrush(g)
            else:
                p.setBrush(off)
            p.drawRoundedRect(r, 1.2, 1.2)
        p.end()


# ── Segmented control ─────────────────────────────────────────────────────────


class SegmentedControl(QWidget):
    """Keys in a recessed slot; the selected one is raised and its lamp lit.
    Left/Right/Home/End move the selection. Ideas from Mantine
    SegmentedControl (MIT) and the Uiverse radio "spicy-fish-10"
    (andrew-demchenk0, MIT)."""

    changed = pyqtSignal(int)

    def __init__(self, options: list[str], current: int = 0, parent=None):
        super().__init__(parent)
        self._options = list(options)
        self._current = max(0, min(current, len(options) - 1))
        self._x = float(self._current)
        self._kbd_focus = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(36)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.setAccessibleName("Sélecteur")
        self._describe()

    def current(self) -> int:
        return self._current

    def current_text(self) -> str:
        return self._options[self._current]

    def set_current(self, index: int, emit: bool = True) -> None:
        index = max(0, min(index, len(self._options) - 1))
        if index == self._current:
            return
        start, self._current = self._x, index
        duration = motion_ms(160)
        if duration and self.isVisible():
            self._anim.stop()
            self._anim.setDuration(duration)
            self._anim.setStartValue(start)
            self._anim.setEndValue(float(index))
            self._anim.start()
        else:
            self._x = float(index)
        self._describe()
        self.update()
        if emit:
            self.changed.emit(index)

    def _describe(self) -> None:
        self.setAccessibleDescription(f"Option choisie : {self.current_text()}")

    def _on_anim(self, v) -> None:
        self._x = float(v)
        self.update()

    def sizeHint(self) -> QSize:
        fm = QFontMetricsF(self.font())
        widest = max((fm.horizontalAdvance(t) for t in self._options), default=40)
        return QSize(round((widest + 44) * len(self._options)) + 8, 36)

    def _key_rect(self, pos: float) -> QRectF:
        w = (self.width() - 8) / len(self._options)
        return QRectF(4 + w * pos, 4, w, self.height() - 8)

    def focusInEvent(self, e):
        self._kbd_focus = is_keyboard_focus(e)
        super().focusInEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            w = (self.width() - 8) / len(self._options)
            self.set_current(int((e.position().x() - 4) // w))
        super().mousePressEvent(e)

    def keyPressEvent(self, e):
        key = e.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.set_current(self._current - 1)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.set_current(self._current + 1)
        elif key == Qt.Key.Key_Home:
            self.set_current(0)
        elif key == Qt.Key.Key_End:
            self.set_current(len(self._options) - 1)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        slot = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(_c(pal.BTN_EDGE), 1))
        p.setBrush(_c(pal.WELL))
        p.drawRoundedRect(slot, 5, 5)
        shade = QLinearGradient(slot.topLeft(), slot.bottomLeft())
        shade.setColorAt(0, _c(pal.WELL_SHADE, 120))
        shade.setColorAt(0.4, _c(pal.WELL_SHADE, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shade)
        p.drawRoundedRect(slot.adjusted(1, 1, -1, -1), 4, 4)

        key = self._key_rect(self._x)
        body = QLinearGradient(key.topLeft(), key.bottomLeft())
        body.setColorAt(0, _c(pal.BTN_TOP))
        body.setColorAt(1, _c(pal.BTN_BOTTOM))
        p.setPen(QPen(_c(pal.BTN_SHADOW), 1))
        p.setBrush(body)
        p.drawRoundedRect(key, 4, 4)
        p.setPen(QPen(_c(pal.LINE_HI, 200), 1))
        p.drawLine(QPointF(key.left() + 4, key.top() + 1), QPointF(key.right() - 4, key.top() + 1))

        fm = QFontMetricsF(self.font())
        for i, text in enumerate(self._options):
            r = self._key_rect(i)
            selected = i == self._current
            tw = fm.horizontalAdvance(text)
            led_size = 9
            total = led_size + 7 + tw
            x = r.center().x() - total / 2
            paint_led(
                p,
                QRectF(x, r.center().y() - led_size / 2, led_size, led_size),
                "accent" if selected else "off",
                glow=selected,
            )
            font = QFont(self.font())
            font.setBold(selected)
            p.setFont(font)
            p.setPen(_c(pal.TEXT if selected else pal.SUB))
            p.drawText(
                QRectF(x + led_size + 7, r.top(), tw + 8, r.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                text,
            )
        if self.hasFocus() and self._kbd_focus:
            p.setPen(QPen(_c(pal.ACCENT), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(key.adjusted(-1, -1, 1, 1), 5, 5)
        p.end()


# ── Spinner ───────────────────────────────────────────────────────────────────


class Spinner(QWidget):
    """Twelve bars, the bright one turning: work in progress with no known
    end. With reduced motion it stays still (all bars half lit)."""

    def __init__(self, size: int = 28, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._step = 0
        self._timer = QTimer(self)
        self._timer.setInterval(85)
        self._timer.timeout.connect(self._tick)
        self.setAccessibleName("Recherche en cours")

    def showEvent(self, e):
        if not reduced_motion():
            self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _tick(self) -> None:
        self._step = (self._step + 1) % 12
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        r = min(self.width(), self.height()) / 2
        still = reduced_motion()
        for i in range(12):
            age = (self._step - i) % 12
            alpha = 150 if still else max(40, 255 - age * 22)
            p.setPen(
                QPen(
                    _c(pal.ACCENT, alpha),
                    max(2.0, r * 0.16),
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            ang = math.radians(90 - i * 30)
            p.drawLine(
                QPointF(c.x() + math.cos(ang) * r * 0.45, c.y() - math.sin(ang) * r * 0.45),
                QPointF(c.x() + math.cos(ang) * r * 0.85, c.y() - math.sin(ang) * r * 0.85),
            )
        p.end()


# ── Keycap ────────────────────────────────────────────────────────────────────


def keycap(text: str, dark: bool = False) -> QLabel:
    """A small key with a printed label, for keyboard shortcuts. ``dark`` for
    the graphite strip. Idea from the Uiverse key "slimy-parrot-86" (MIT)."""
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    if dark:
        top, bottom, edge, color = "#3A3A3D", "#2A2A2D", "#0E0E0F", pal.SIDE_TEXT
    else:
        top, bottom, edge, color = pal.BTN_TOP, pal.BTN_BOTTOM, pal.BTN_SHADOW, pal.SUB
    lbl.setStyleSheet(
        "QLabel {"
        f" color: {color}; font-size: 10px; font-weight: 700;"
        f" background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {top}, stop:1 {bottom});"
        f" border: 1px solid {edge}; border-bottom: 2px solid {edge}; border-radius: 3px;"
        " padding: 0px 5px; min-height: 14px; }"
    )
    return lbl


def plate_qss(name: str, hover: bool = False, radius: int = pal.RADIUS) -> str:
    """Stylesheet of a machined plate: satin gradient, light on the top edge."""
    rule = (
        f"QFrame#{name} {{"
        f" background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
        f" stop:0 {pal.SURFACE}, stop:1 {pal.SURFACE_LOW});"
        f" border: 1px solid {pal.LINE}; border-top: 1px solid {pal.LINE_HI};"
        f" border-bottom: 1px solid {pal.LINE2}; border-radius: {radius}px; }}"
    )
    if hover:
        rule += (
            f"QFrame#{name}:hover {{ border: 1px solid {pal.ACCENT}; }}"
            f"QFrame#{name}:focus {{ border: 2px solid {pal.ACCENT}; }}"
        )
    return rule


def console_qss(widget: str = "QTextEdit") -> str:
    """A carbon read-out screen for command output (same in both themes)."""
    return (
        f"{widget} {{ background-color: #111113; color: #D9E6DE;"
        " selection-background-color: #FF6A00; selection-color: #111113;"
        " border: 1px solid #000000; border-top: 2px solid #000000;"
        " border-radius: 4px; padding: 10px; }"
    )


def path_rounded(rect: QRectF, r: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, r, r)
    return path
