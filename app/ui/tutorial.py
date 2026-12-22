# ruff: noqa: RUF001  (typographic apostrophes in the French texts are intended)
"""Lumi's guided tour: six steps over the real screens of the main window.

The tour is an overlay inside the main window (no web view, no extra
window). For each step it shows the right screen, dims the window except
the element being explained, circles that element and shows a speech card
with Lumi, the mascot, and the Passer / Retour / Suivant / Terminer buttons.

Everything is laid out in device-independent pixels from the live geometry
of the widgets, so it follows window resizes, Windows display scaling and
moves between screens. The progress and the end of the tour are kept in the
settings file (``tutorial_step``, ``tutorial_done``): a tour left half-way
resumes at the same step on the next launch.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PyQt6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QVBoxLayout, QWidget

from app.core.settings import load_settings, save_settings
from app.ui.palette import ACCENT, ACCENT_TEXT, DIM, IS_DARK, LINE, MUTED, SURFACE, TEXT, TEXT2
from app.ui.system_prefs import reduced_motion

if TYPE_CHECKING:
    from app.ui.main_window import MainWindow

_log = logging.getLogger("lumina.tutorial")

LUMI_DIR = Path(__file__).resolve().parent / "assets" / "lumi"
ILLUSTRATIONS = ("bonjour", "support", "partitions", "protection", "analyse", "photo")

# Screen indices, as in main_window (not imported: main_window imports us).
_HOME, _RESULTS, _SD, _PARTITIONS, _TOOLS = 0, 2, 3, 4, 6

_DIM = QColor(DIM)  # the window behind the tour
_DIM.setAlpha(140 if IS_DARK else 92)
_HALO = QColor(255, 255, 255, 60 if IS_DARK else 150)  # light rim around the circled element
_CARD_W = 600  # speech card width at full size
_MARGIN = 20  # card and preview distance to the edges
_GAP = 16  # distance between card and element
_PAD = 6  # ring distance around the element


@dataclass(frozen=True)
class TourStep:
    screen: int
    illustration: str
    title: str
    text: str
    target: Callable[[MainWindow], list[QWidget]]
    place: tuple[str, ...] = ("below", "above", "right", "left")
    preview: bool = False  # draw the scan-mode window over the screen


def _visible(widgets: list[QWidget | None]) -> list[QWidget]:
    return [w for w in widgets if w is not None and w.isVisible() and w.width() > 0]


def _layout_widgets(layout: QLayout | None) -> list[QWidget]:
    if layout is None:
        return []
    out = []
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item is not None and item.widget() is not None:
            out.append(item.widget())
    return _visible(out)


def _home_target(w: MainWindow) -> list[QWidget]:
    return _visible([w.sidebar_item(_HOME)])


def _sd_target(w: MainWindow) -> list[QWidget]:
    items = _layout_widgets(getattr(w.screen_widget(_SD), "_layout", None))
    if items:
        return items[:1]
    from app.ui.widgets import PageHeader

    return _visible([w.screen_widget(_SD).findChild(PageHeader)])


def _partitions_target(w: MainWindow) -> list[QWidget]:
    return _layout_widgets(getattr(w.screen_widget(_PARTITIONS), "_parts_lay", None))


def _tools_target(w: MainWindow) -> list[QWidget]:
    return _visible([w.screen_widget(_TOOLS).findChild(QFrame, "ToolCard")])


def _results_target(w: MainWindow) -> list[QWidget]:
    return _visible([getattr(w.screen_widget(_RESULTS), "_recover_btn", None)])


STEPS: tuple[TourStep, ...] = (
    TourStep(
        _HOME,
        "bonjour",
        "Bonjour, moi c’est Lumi !",
        "Je vous aide à retrouver vos fichiers. Pour commencer, repérez le disque où ils "
        "se trouvaient. Vous hésitez ? Faisons le tour ensemble.",
        _home_target,
        ("center", "right", "below"),
    ),
    TourStep(
        _SD,
        "support",
        "Une clé USB ou une carte SD ?",
        "Branchez-la, puis cliquez sur « Actualiser » si elle n’apparaît pas. Vérifiez son "
        "nom et sa capacité avant de choisir « Analyser ».",
        _sd_target,
    ),
    TourStep(
        _PARTITIONS,
        "partitions",
        "Une partition, c’est quoi ?",
        "Un disque peut être divisé en plusieurs espaces, appelés partitions. Windows peut "
        "leur attribuer une lettre. C: et D: ne désignent donc pas forcément deux disques "
        "différents.",
        _partitions_target,
    ),
    TourStep(
        _TOOLS,
        "protection",
        "Travaillez sur une copie",
        "Une image disque est une copie du contenu d’un disque dans un fichier. "
        "Enregistrez-la sur un autre disque physique. Vous pourrez ensuite analyser cette "
        "copie.",
        _tools_target,
    ),
    TourStep(
        _TOOLS,
        "analyse",
        "Quel scan choisir ?",
        "Le scan rapide cherche les noms et dossiers d’origine. Si des fichiers manquent, le "
        "scan complet examine le support secteur par secteur. Il prend plus de temps.",
        lambda w: [],
        ("below", "above"),
        preview=True,
    ),
    TourStep(
        _RESULTS,
        "photo",
        "Gardez l’original intact",
        "Cochez les fichiers voulus, puis cliquez sur « Récupérer ». Enregistrez-les sur un "
        "autre disque physique pour éviter d’écraser des données. Vérifiez ensuite que vos "
        "fichiers s’ouvrent.",
        _results_target,
        ("above", "left"),
    ),
)


# ── Progress, kept in settings.json ───────────────────────────────────────────


def tour_state(path: str | Path | None = None) -> tuple[bool, int]:
    """(tour finished or skipped, step to resume at)."""
    s = load_settings(path)
    step = s.get("tutorial_step", 0)
    return bool(s.get("tutorial_done", False)), step if 0 <= step < len(STEPS) else 0


def save_tour_state(done: bool, step: int, path: str | Path | None = None) -> None:
    try:
        s = load_settings(path)
        s["tutorial_done"] = done
        s["tutorial_step"] = 0 if done else step
        save_settings(s, path)
    except OSError as exc:  # a read-only profile must not break the tour
        _log.warning("Cannot save the tour progress: %s", exc)


def should_autostart(path: str | Path | None = None) -> bool:
    return not tour_state(path)[0]


# ── Drawing helpers ───────────────────────────────────────────────────────────


def lumi_pixmap(name: str, size: int, ratio: float) -> QPixmap:
    """Lumi at ``size`` device-independent pixels, sharp at ``ratio``."""
    src = QPixmap(str(LUMI_DIR / f"{name}.png"))
    if src.isNull():
        return QPixmap()
    px = src.scaled(
        round(size * ratio),
        round(size * ratio),
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    px.setDevicePixelRatio(ratio)
    return px


def _shadow(p: QPainter, rect: QRectF, radius: float) -> None:
    """Soft drop shadow: a few widening, fading rounded rectangles."""
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(10, 0, -1):
        p.setBrush(QColor(0, 0, 0, 9 if IS_DARK else 5))
        r = rect.adjusted(-i, -i + 6, i, i + 6)
        p.drawRoundedRect(r, radius + i, radius + i)


def place_card(
    size: tuple[int, int],
    target: QRect,
    bounds: QRect,
    order: tuple[str, ...],
    content: QRect | None = None,
) -> QRect:
    """Where the card goes: the first spot in ``order`` where it fits without
    covering ``target``, else the spot that covers the least of it.

    Spots: ``below``, ``above``, ``right``, ``left`` of the target, or
    ``center`` of ``content`` (the screen area right of the sidebar)."""
    w, h = size
    right_half = target.center().x() > bounds.center().x()

    def clamp(x: int, y: int) -> QRect:
        x = max(bounds.left(), min(x, bounds.right() - w + 1))
        y = max(bounds.top(), min(y, bounds.bottom() - h + 1))
        return QRect(x, y, w, h)

    def candidate(side: str) -> QRect:
        if side == "center":
            c = (content or bounds).center()
            return clamp(c.x() - w // 2, c.y() - h // 2)
        x_aligned = target.right() - w + 1 if right_half else target.left()
        if side == "below":
            return clamp(x_aligned, target.bottom() + _GAP)
        if side == "above":
            return clamp(x_aligned, target.top() - _GAP - h)
        if side == "right":
            return clamp(target.right() + _GAP, target.top())
        return clamp(target.left() - _GAP - w, target.top())

    spots = [candidate(s) for s in order]
    for spot in spots:
        if not spot.intersects(target):
            return spot
    corners = [
        clamp(bounds.right(), bounds.bottom()),
        clamp(bounds.left(), bounds.bottom()),
        clamp(bounds.right(), bounds.top()),
        clamp(bounds.left(), bounds.top()),
    ]

    def covered(r: QRect) -> int:
        i = r.intersected(target)
        return i.width() * i.height()

    return min(spots + corners, key=covered)


# ── The speech card ───────────────────────────────────────────────────────────


class _LumiCard(QFrame):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("LumiCard")
        self.setStyleSheet(
            f"QFrame#LumiCard {{ background-color: {SURFACE}; border: 1px solid {LINE};"
            f" border-top: 3px solid {ACCENT}; border-radius: 6px; }}"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 18, 22, 16)
        row.setSpacing(14)

        self.lumi = QLabel()
        self.lumi.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.lumi, alignment=Qt.AlignmentFlag.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(6)
        self.kicker = QLabel()
        self.kicker.setStyleSheet(f"color: {ACCENT_TEXT}; font-size: 12px; font-weight: 700;")
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setStyleSheet(f"color: {TEXT}; font-size: 20px; font-weight: 700;")
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setStyleSheet(f"color: {TEXT2}; font-size: 14px;")
        col.addWidget(self.kicker)
        col.addWidget(self.title)
        col.addWidget(self.text)
        col.addSpacing(6)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.skip_btn = QPushButton("Passer")
        self.skip_btn.setProperty("flat", True)
        self.skip_btn.setStyleSheet(f"color: {MUTED};")
        self.back_btn = QPushButton("Retour")
        self.next_btn = QPushButton("Suivant →")
        self.next_btn.setProperty("primary", True)
        for b in (self.skip_btn, self.back_btn, self.next_btn):
            b.setAutoDefault(False)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        buttons.addWidget(self.skip_btn)
        buttons.addStretch()
        buttons.addWidget(self.back_btn)
        buttons.addWidget(self.next_btn)
        col.addLayout(buttons)
        row.addLayout(col, stretch=1)

    def fit(self, width: int) -> tuple[int, int]:
        self.setFixedWidth(width)
        lay = self.layout()
        h = lay.totalHeightForWidth(width) if lay.hasHeightForWidth() else lay.sizeHint().height()
        h = max(h, lay.totalMinimumSize().height())
        self.setFixedHeight(h)
        return width, h


# ── The overlay ───────────────────────────────────────────────────────────────


class TourOverlay(QWidget):
    """The guided tour, drawn over ``window`` (a MainWindow)."""

    def __init__(self, window: MainWindow, settings_path: str | Path | None = None, start: int = 0):
        super().__init__(window)
        self.setObjectName("LuminaTour")
        self._win = window
        self._settings_path = settings_path
        self._step = max(0, min(start, len(STEPS) - 1))
        self._origin_screen = window.current_screen()
        self._ring = QRectF()
        self._ring_from = QRectF()
        self._ring_to = QRectF()
        self._avoid = QRect()
        self._preview: QPixmap | None = None
        self._preview_modes = QRect()
        self._preview_rect = QRectF()
        self._closed = False

        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setGeometry(window.rect())

        self._card = _LumiCard(self)
        self._card.next_btn.clicked.connect(self.next)
        self._card.back_btn.clicked.connect(self.back)
        self._card.skip_btn.clicked.connect(self.skip)

        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        for key, slot in (
            (Qt.Key.Key_Escape, self.skip),
            (Qt.Key.Key_Right, self.next),
            (Qt.Key.Key_Return, self.next),
            (Qt.Key.Key_Enter, self.next),
            (Qt.Key.Key_Left, self.back),
        ):
            QShortcut(QKeySequence(key), self, slot, context=ctx)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._on_anim)

        # Widgets move: async disk lists, the 5 s SD refresh, screen fades.
        self._watch = QTimer(self)
        self._watch.setInterval(400)
        self._watch.timeout.connect(self._relayout)
        # The circled widget and its parents: a move or resize of any of them
        # (a layout settling after the screen change) moves the card at once.
        self._watched: list[QWidget] = []
        self._card_size: tuple[int, int] = (0, 0)
        self._relayout_queued = False

        window.installEventFilter(self)

    # ── Public ────────────────────────────────────────────────────────────────

    @property
    def step(self) -> int:
        return self._step

    def start(self) -> None:
        self.raise_()
        self.show()
        self._watch.start()
        handle = self._win.windowHandle()
        if handle is not None:
            handle.screenChanged.connect(lambda _s: self._go(self._step, animate=False))
        self._go(self._step, animate=False)
        self.setFocus()

    def next(self) -> None:
        if self._step >= len(STEPS) - 1:
            self.finish()
        else:
            self._go(self._step + 1)

    def back(self) -> None:
        if self._step > 0:
            self._go(self._step - 1)

    def skip(self) -> None:
        self.finish()

    def finish(self) -> None:
        if self._closed:
            return
        self._closed = True
        save_tour_state(True, 0, self._settings_path)
        self._watch.stop()
        self._win.removeEventFilter(self)
        self._unwatch()
        self._win.show_screen(self._origin_screen)
        self.hide()
        self.deleteLater()
        self._win.tour_closed()

    # ── Steps ─────────────────────────────────────────────────────────────────

    def _go(self, index: int, animate: bool = True) -> None:
        self._step = index
        step = STEPS[index]
        save_tour_state(False, index, self._settings_path)
        self._win.show_screen(step.screen)

        card = self._card
        card.kicker.setText(f"Découvrir Lumina  ·  {index + 1} / {len(STEPS)}")
        card.title.setText(step.title)
        card.text.setText(step.text)
        card.back_btn.setVisible(index > 0)
        card.next_btn.setText(
            "Terminer"
            if index == len(STEPS) - 1
            else "Faire la visite →"
            if index == 0
            else "Suivant →"
        )
        self._preview = self._grab_preview() if step.preview else None
        self._ring_from = QRectF(self._ring)
        self._relayout(force=True)
        if animate and not self._ring_from.isNull() and not reduced_motion():
            self._anim.stop()
            self._anim.start()
        else:
            self._ring = QRectF(self._ring_to)
        card.next_btn.setFocus()
        # The screen fades in over ~300 ms: measure again once it is in place.
        QTimer.singleShot(320, self._relayout)

    def _grab_preview(self) -> QPixmap | None:
        """The real scan-mode window, painted into a picture (never shown)."""
        from app.ui.main_window import _ScanModeDialog

        dlg = _ScanModeDialog({"name": "Votre disque"})
        dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        dlg.show()
        dlg.adjustSize()
        pix = dlg.grab()
        self._preview_modes = dlg._quick_btn.geometry().united(dlg._deep_btn.geometry())
        dlg.hide()
        dlg.deleteLater()
        return pix

    # ── Layout ────────────────────────────────────────────────────────────────

    def _content_rect(self) -> QRect:
        """The area right of the sidebar, in overlay coordinates."""
        area = self._win.content_rect()
        return QRect(self.mapFrom(self._win, area.topLeft()), area.size())

    def _follow(self, widgets: list[QWidget]) -> None:
        """Watch the target widgets and their parents for moves and resizes."""
        chain: list[QWidget] = []
        for w in widgets:
            cur: QWidget | None = w
            while cur is not None and cur is not self._win:
                if cur not in chain:
                    chain.append(cur)
                cur = cur.parentWidget()
        if chain == self._watched:
            return
        self._unwatch()
        for w in chain:
            w.installEventFilter(self)
        self._watched = chain

    def _unwatch(self) -> None:
        for w in self._watched:
            with contextlib.suppress(RuntimeError):  # already deleted by Qt
                w.removeEventFilter(self)
        self._watched = []

    def _queue_relayout(self) -> None:
        if self._relayout_queued or self._closed:
            return
        self._relayout_queued = True

        def run() -> None:
            self._relayout_queued = False
            self._relayout()

        QTimer.singleShot(0, run)

    def _target_rect(self) -> QRect:
        rect = QRect()
        widgets = STEPS[self._step].target(self._win)
        self._follow(widgets)
        for w in widgets:
            r = QRect(w.mapTo(self._win, QPoint(0, 0)), w.size())
            rect = r if rect.isNull() else rect.united(r)
        if rect.isNull():
            return rect
        visible = self._content_rect().united(self._win.sidebar_rect())
        return QRect(self.mapFrom(self._win, rect.topLeft()), rect.size()).intersected(visible)

    def _relayout(self, force: bool = False) -> None:
        if self._closed:
            return
        if self.geometry() != self._win.rect():
            self.setGeometry(self._win.rect())
        bounds = self.rect().adjusted(_MARGIN, _MARGIN, -_MARGIN, -_MARGIN)
        step = STEPS[self._step]

        width = min(_CARD_W, bounds.width())
        lumi = 128 if width >= 520 else 92
        ratio = self.devicePixelRatioF()
        key = (step.illustration, lumi, ratio)
        if self._card.lumi.property("lumi_key") != repr(key):
            self._card.lumi.setFixedSize(lumi, lumi)
            self._card.lumi.setPixmap(lumi_pixmap(step.illustration, lumi, ratio))
            self._card.lumi.setProperty("lumi_key", repr(key))
        size = self._card.fit(width)

        if self._preview is not None:
            ring, avoid = self._layout_preview(size)
        else:
            target = self._target_rect()
            if target.isNull():  # nothing to circle (still loading): centre the card
                ring, avoid = QRectF(), QRect()
            else:
                ring = QRectF(target).adjusted(-_PAD, -_PAD, _PAD, _PAD)
                avoid = ring.toAlignedRect()

        # fit() can return a new height once the labels know their real width
        # (text wrapping differs between platforms): place the card again then.
        same = ring == self._ring_to and avoid == self._avoid and size == self._card_size
        if not force and same and self._card.isVisible():
            return
        self._ring_to, self._avoid, self._card_size = ring, avoid, size
        if self._anim.state() != QVariantAnimation.State.Running:
            self._ring = QRectF(ring)

        if avoid.isNull():
            c = self._content_rect().center()
            spot = QRect(c.x() - size[0] // 2, c.y() - size[1] // 2, *size)
        else:
            spot = place_card(size, avoid, bounds, step.place, self._content_rect())
        self._card.setGeometry(spot)
        self._card.show()
        self._card.raise_()
        self.update()

    def _layout_preview(self, card: tuple[int, int]) -> tuple[QRectF, QRect]:
        """Fit the scan-mode picture in the content area, above the card."""
        assert self._preview is not None
        area = self._content_rect().adjusted(_MARGIN, _MARGIN, -_MARGIN, -_MARGIN)
        src = self._preview.deviceIndependentSize()
        room_h = area.height() - card[1] - _GAP - 8
        scale = min(1.0, area.width() / src.width(), max(room_h, 120) / src.height())
        w, h = src.width() * scale, src.height() * scale
        top = area.top() + max(0.0, (room_h - h) / 2)
        self._preview_rect = QRectF(area.center().x() - w / 2, top, w, h)
        m = self._preview_modes
        ring = QRectF(
            self._preview_rect.left() + m.x() * scale,
            self._preview_rect.top() + m.y() * scale,
            m.width() * scale,
            m.height() * scale,
        ).adjusted(-_PAD, -_PAD, _PAD, _PAD)
        return ring, self._preview_rect.toAlignedRect()

    def _on_anim(self, t: Any) -> None:
        a, b, t = self._ring_from, self._ring_to, float(t)
        if a.isNull() or b.isNull():
            self._ring = QRectF(b)
        else:
            self._ring = QRectF(
                a.x() + (b.x() - a.x()) * t,
                a.y() + (b.y() - a.y()) * t,
                a.width() + (b.width() - a.width()) * t,
                a.height() + (b.height() - a.height()) * t,
            )
        self.update()

    # ── Qt events ─────────────────────────────────────────────────────────────

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._win and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            QTimer.singleShot(0, lambda: self._relayout(force=True))
        elif obj in self._watched and event.type() in (
            QEvent.Type.Move,
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.Hide,
        ):
            self._queue_relayout()
        return False

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        full = QPainterPath()
        full.addRect(QRectF(self.rect()))
        ring = QRectF(self._ring)
        if self._preview is None and not ring.isNull():
            hole = QPainterPath()
            hole.addRoundedRect(ring, 10, 10)
            full = full.subtracted(hole)
        p.fillPath(full, _DIM)

        if self._preview is not None:
            r = self._preview_rect
            _shadow(p, r, 10)
            clip = QPainterPath()
            clip.addRoundedRect(r, 10, 10)
            p.save()
            p.setClipPath(clip)
            p.drawPixmap(r, self._preview, QRectF(self._preview.rect()))
            p.restore()
            p.setPen(QPen(QColor(LINE), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, 10, 10)

        if not ring.isNull():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_HALO, 7))
            p.drawRoundedRect(ring.adjusted(-3, -3, 3, 3), 13, 13)
            p.setPen(QPen(QColor(ACCENT), 3))
            p.drawRoundedRect(ring, 10, 10)

        if self._card.isVisible():
            _shadow(p, QRectF(self._card.geometry()), 12)
        p.end()

    # The window behind does not react while the tour is open.
    def mousePressEvent(self, e) -> None:
        e.accept()

    def mouseReleaseEvent(self, e) -> None:
        e.accept()

    def mouseDoubleClickEvent(self, e) -> None:
        e.accept()

    def wheelEvent(self, e) -> None:
        e.accept()
