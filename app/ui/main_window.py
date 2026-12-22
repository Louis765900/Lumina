"""
Lumina — main window.

The window keeps the operating system's own frame (title bar, minimise,
maximise and close buttons, snapping, the logo from the window icon): it
looks native on Windows, macOS and Linux. Inside: a navigation column on the
left, the screens in a QStackedWidget, a thin status bar at the bottom.
"""

from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QAction, QColor, QKeySequence, QPainter, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app.core.version import DISPLAY_VERSION
from app.ui.glyphs import glyph
from app.ui.icons import app_icon, app_pixmap
from app.ui.palette import (
    ACCENT,
    ACCENT_SOFT,
    ACCENT_SOFT2,
    ACCENT_TEXT,
    BG,
    BTN_BOTTOM,
    BTN_EDGE,
    BTN_PRESSED_BOTTOM,
    BTN_PRESSED_TOP,
    BTN_SHADOW,
    BTN_TOP,
    LINE,
    SIDE_ACTIVE,
    SIDE_HOVER,
    SIDE_LINE,
    SIDE_MUTED,
    SIDE_TEXT,
    SIDEBAR,
    SUB,
    SURFACE,
    SURFACE_LOW,
    TEXT,
)
from app.ui.screen_home import HomeScreen
from app.ui.screen_partitions import PartitionsScreen
from app.ui.screen_repair import RepairScreen
from app.ui.screen_results import ResultsScreen
from app.ui.screen_scan import ScanScreen
from app.ui.screen_sd_card import SdCardScreen
from app.ui.screen_tools import ToolsScreen
from app.ui.system_prefs import reduced_motion
from app.ui.titanium import Led, keycap, paint_led

# ── Indices des écrans ────────────────────────────────────────────────────────
IDX_HOME       = 0
IDX_SCAN       = 1
IDX_RESULTS    = 2
IDX_SD         = 3
IDX_PARTITIONS = 4
IDX_REPAIR     = 5
IDX_TOOLS      = 6


# ═══════════════════════════════════════════════════════════════════════════════
#  Barre latérale
# ═══════════════════════════════════════════════════════════════════════════════


class NavItem(QWidget):
    """One line of the graphite control strip: a lamp, an icon and a label.
    The active line is pressed into the strip and its orange lamp is lit.
    Reachable with Tab; Enter or Space opens it."""

    clicked = pyqtSignal(int)

    def __init__(self, icon: str, label: str, idx: int, parent=None):
        super().__init__(parent)
        self._idx = idx
        self._icon = icon
        self._active = False
        self._hover = False
        self._kbd_focus = False  # ring only when reached with the keyboard

        self.setFixedHeight(38)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(label)

        row = QHBoxLayout(self)
        row.setContentsMargins(24, 0, 10, 0)
        row.setSpacing(11)

        self._ico = QLabel()
        self._ico.setFixedSize(20, 20)
        self._ico.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._lbl = QLabel(label)
        self._lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        row.addWidget(self._ico)
        row.addWidget(self._lbl)
        self._refresh()

    def set_active(self, v: bool):
        self._active = v
        self.setAccessibleDescription("Écran affiché" if v else "")
        self._refresh()

    def _refresh(self):
        color = ACCENT if self._active else SIDE_MUTED
        self._ico.setPixmap(glyph(self._icon, color, 19))
        weight = 600 if self._active else 500
        text = "#FFFFFF" if self._active else SIDE_TEXT
        self._lbl.setStyleSheet(
            f"color: {text}; font-size: 13px; font-weight: {weight}; background: transparent;"
        )
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 1.5, -0.5, -1.5)
        if self._active:
            # Pressed into the strip: darker well, shade at the top edge.
            p.setPen(QColor("#000000"))
            p.setBrush(QColor(SIDE_ACTIVE))
            p.drawRoundedRect(rect, 4, 4)
            p.setPen(QColor(255, 255, 255, 18))
            p.drawLine(rect.bottomLeft() + QPointF(4, 0.5), rect.bottomRight() + QPointF(-4, 0.5))
        elif self._hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(SIDE_HOVER))
            p.drawRoundedRect(rect, 4, 4)
        if self._idx >= 0:
            led = QRectF(5, (self.height() - 12) / 2, 12, 12)
            paint_led(p, led, "accent" if self._active else "off", glow=self._active)
        if self.hasFocus() and self._kbd_focus:
            p.setPen(QColor(ACCENT))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        p.end()

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def focusInEvent(self, e):
        self._kbd_focus = e.reason() in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        self.update()
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self.update()
        super().focusOutEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self._idx)
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._idx)
        super().mousePressEvent(e)


class Sidebar(QWidget):
    nav_requested = pyqtSignal(int)
    tour_requested = pyqtSignal()
    appearance_requested = pyqtSignal(QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("LuminaSidebar")
        self.setFixedWidth(232)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QWidget#LuminaSidebar {{ background-color: {SIDEBAR};"
            " border-right: 1px solid #000000; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 16, 10, 12)
        root.setSpacing(2)

        # Logo + nom
        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 0, 0)
        brand.setSpacing(10)
        logo = QLabel()
        logo.setFixedSize(32, 32)
        logo.setPixmap(app_pixmap(32))
        name_col = QVBoxLayout()
        name_col.setSpacing(0)
        name = QLabel("Lumina")
        name.setStyleSheet("color: #FFFFFF; font-size: 16px; font-weight: 700;")
        tag = QLabel("Récupération de données")
        tag.setStyleSheet(f"color: {SIDE_MUTED}; font-size: 11px;")
        name_col.addWidget(name)
        name_col.addWidget(tag)
        brand.addWidget(logo)
        brand.addLayout(name_col)
        brand.addStretch()
        root.addLayout(brand)
        root.addSpacing(20)

        self._items: list[NavItem] = []

        root.addWidget(self._section("Récupération"))
        for icon, label, idx in [
            ("disk", "Disques", IDX_HOME),
            ("sd", "Cartes SD et USB", IDX_SD),
        ]:
            self._add(root, icon, label, idx)

        root.addSpacing(14)
        root.addWidget(self._section("Outils"))
        for icon, label, idx in [
            ("partitions", "Partitions", IDX_PARTITIONS),
            ("pulse", "Diagnostic", IDX_REPAIR),
            ("tools", "Outils avancés", IDX_TOOLS),
        ]:
            self._add(root, icon, label, idx)

        root.addStretch()

        self.tour_item = NavItem("help", "Visite guidée", -1)
        self.tour_item.setToolTip("Revoir la visite de Lumina avec Lumi (F1)")
        self.tour_item.clicked.connect(lambda _idx: self.tour_requested.emit())
        tour_key = keycap("F1", dark=True)
        tour_key.setParent(self.tour_item)
        self.tour_item.layout().addWidget(tour_key)
        root.addWidget(self.tour_item)

        self.appearance_item = NavItem("settings", "Apparence", -1)
        self.appearance_item.setToolTip("Thème clair ou sombre, animations")
        self.appearance_item.clicked.connect(
            lambda _idx: self.appearance_requested.emit(
                self.appearance_item.mapToGlobal(QPoint(self.appearance_item.width(), 0))
            )
        )
        root.addWidget(self.appearance_item)
        root.addSpacing(10)

        rule = QFrame()
        rule.setFixedHeight(1)
        rule.setStyleSheet(f"background-color: {SIDE_LINE}; border: none;")
        root.addWidget(rule)
        root.addSpacing(8)

        ver = QLabel(DISPLAY_VERSION)
        ver.setContentsMargins(12, 0, 0, 0)
        ver.setStyleSheet(f"color: {SIDE_MUTED}; font-size: 11px;")
        root.addWidget(ver)

    def _add(self, root: QVBoxLayout, icon: str, label: str, idx: int) -> None:
        item = NavItem(icon, label, idx)
        item.clicked.connect(self.nav_requested)
        self._items.append(item)
        root.addWidget(item)

    @staticmethod
    def _section(title: str) -> QLabel:
        lbl = QLabel(title.upper())
        lbl.setContentsMargins(14, 0, 0, 6)
        lbl.setStyleSheet(
            f"color: {SIDE_MUTED}; font-size: 10px; font-weight: 700; letter-spacing: 1.2px;"
        )
        return lbl

    def item(self, idx: int) -> NavItem | None:
        return next((i for i in self._items if i._idx == idx), None)

    def set_active(self, idx: int):
        active = IDX_HOME if idx in (IDX_SCAN, IDX_RESULTS) else idx
        for item in self._items:
            item.set_active(item._idx == active)


# ═══════════════════════════════════════════════════════════════════════════════
#  Choix du mode d'analyse
# ═══════════════════════════════════════════════════════════════════════════════


class _ModeCard(QPushButton):
    """A large selectable choice: icon, title, description."""

    def __init__(self, icon: str, title: str, desc: str, badge: str = "", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(136)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._icon_name = icon

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        self._ico = QLabel()
        self._ico.setFixedSize(22, 22)
        top.addWidget(self._ico)
        self._title = QLabel(title)
        top.addWidget(self._title)
        top.addStretch()
        if badge:
            b = QLabel(badge)
            b.setStyleSheet(
                f"color: {ACCENT_TEXT}; background: {ACCENT_SOFT}; border: 1px solid {ACCENT_SOFT2};"
                "border-radius: 2px; padding: 1px 6px; font-size: 11px; font-weight: 700;"
            )
            top.addWidget(b)
        self._led = Led("off", 12)
        top.addWidget(self._led)
        lay.addLayout(top)
        body = QLabel(desc)
        body.setWordWrap(True)
        body.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        lay.addWidget(body)
        lay.addStretch()
        self.setAccessibleName(title)
        self.toggled.connect(self._restyle)
        self._restyle(False)

    def _restyle(self, on: bool):
        # A big key: raised when free, pressed in (and its lamp lit) when chosen.
        if on:
            face = f"stop:0 {BTN_PRESSED_TOP}, stop:1 {BTN_PRESSED_BOTTOM}"
            edges = f"border: 2px solid {ACCENT}; border-bottom: 2px solid {ACCENT};"
        else:
            face = f"stop:0 {BTN_TOP}, stop:1 {BTN_BOTTOM}"
            edges = f"border: 1px solid {BTN_EDGE}; border-bottom: 3px solid {BTN_SHADOW};"
        self.setStyleSheet(
            "QPushButton { background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
            f" {face}); {edges} border-radius: 5px; text-align: left; padding: 0px; }}"
            f"QPushButton:hover {{ border: {2 if on else 1}px solid {ACCENT};"
            f" border-bottom: {2 if on else 3}px solid {ACCENT}; }}"
            f"QPushButton:focus {{ border: 2px solid {ACCENT}; }}"
        )
        self._ico.setPixmap(glyph(self._icon_name, ACCENT if on else SUB, 22))
        self._title.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 700;")
        self._led.set_state("accent" if on else "off")


class _ScanModeDialog(QDialog):
    def __init__(self, disk: dict, parent=None):
        super().__init__(parent)
        self._chosen = "deep"
        self.setModal(True)
        name = disk.get("name", "Disque")
        self.setWindowTitle(f"Analyser — {name}")
        self.setMinimumWidth(620)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 20)
        root.setSpacing(14)

        head = QLabel("Comment voulez-vous analyser ce disque ?")
        head.setStyleSheet(f"color: {TEXT}; font-size: 17px; font-weight: 600;")
        root.addWidget(head)
        sub = QLabel(name)
        sub.setStyleSheet(f"color: {SUB}; font-size: 13px;")
        root.addWidget(sub)

        modes = QHBoxLayout()
        modes.setSpacing(12)
        self._quick_btn = _ModeCard(
            "search",
            "Scan rapide",
            "Retrouve les fichiers avec leurs noms et leurs dossiers d'origine "
            "(NTFS, FAT). Quelques minutes.",
        )
        self._deep_btn = _ModeCard(
            "disk",
            "Scan complet",
            "Parcourt tout le disque, secteur par secteur\u00a0: photos, vidéos et "
            "documents, même effacés depuis longtemps.",
            badge="Recommandé",
        )
        self._quick_btn.clicked.connect(lambda: self._select("quick"))
        self._deep_btn.clicked.connect(lambda: self._select("deep"))
        modes.addWidget(self._quick_btn)
        modes.addWidget(self._deep_btn)
        root.addLayout(modes)

        root.addSpacing(4)
        btns = QHBoxLayout()
        btns.addStretch()
        cancel = QPushButton("Annuler")
        cancel.clicked.connect(self.reject)
        start = QPushButton("Démarrer")
        start.setProperty("primary", True)
        start.setDefault(True)
        start.clicked.connect(self.accept)
        btns.addWidget(cancel)
        btns.addSpacing(6)
        btns.addWidget(start)
        root.addLayout(btns)

        self._select("deep")

    def _select(self, mode: str):
        self._chosen = mode
        self._quick_btn.setChecked(mode == "quick")
        self._deep_btn.setChecked(mode == "deep")

    def chosen_mode(self) -> str:
        return self._chosen


# ═══════════════════════════════════════════════════════════════════════════════
#  Fenêtre principale
# ═══════════════════════════════════════════════════════════════════════════════


class MainWindow(QMainWindow):

    _fade_gen = 0  # bumped by each screen transition

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Lumina")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(960, 620)
        self.resize(1200, 760)

        central = QWidget()
        central.setObjectName("LuminaCentral")
        central.setStyleSheet(f"QWidget#LuminaCentral {{ background-color: {BG}; }}")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self._sidebar = Sidebar()
        self._sidebar.nav_requested.connect(self._on_nav)
        self._sidebar.tour_requested.connect(lambda: self.start_tour(resume=False))
        self._sidebar.appearance_requested.connect(self._show_appearance_menu)
        body.addWidget(self._sidebar)

        self._stack = QStackedWidget()
        self._stack.setObjectName("LuminaStack")
        self._stack.setStyleSheet(f"QStackedWidget#LuminaStack {{ background-color: {BG}; }}")
        body.addWidget(self._stack, stretch=1)

        root.addLayout(body, stretch=1)

        # Barre d'état
        status_bar = QFrame()
        status_bar.setObjectName("LuminaStatus")
        status_bar.setFixedHeight(28)
        status_bar.setStyleSheet(
            f"QFrame#LuminaStatus {{ background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
            f" stop:0 {SURFACE}, stop:1 {SURFACE_LOW}); border-top: 1px solid {LINE}; }}"
        )
        sb_row = QHBoxLayout(status_bar)
        sb_row.setContentsMargins(14, 0, 14, 0)
        sb_row.setSpacing(8)
        self._status_led = Led("ok", 11)
        sb_row.addWidget(self._status_led)
        self._status_lbl = QLabel("Prêt")
        self._status_lbl.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        sb_row.addWidget(self._status_lbl)
        sb_row.addStretch()
        root.addWidget(status_bar)

        # ── Creer les ecrans ─────────────────────────────────────────────────
        self._home       = HomeScreen()
        self._scan       = ScanScreen()
        self._results    = ResultsScreen()
        self._sd         = SdCardScreen()
        self._partitions = PartitionsScreen()
        self._repair     = RepairScreen()
        self._tools      = ToolsScreen()

        for screen in (
            self._home, self._scan, self._results,
            self._sd, self._partitions, self._repair, self._tools,
        ):
            self._stack.addWidget(screen)

        # ── Connexions de signaux ─────────────────────────────────────────────
        self._home.disk_selected.connect(self._go_scan)
        self._home.history_scan_requested.connect(self._go_results)
        self._sd.disk_selected.connect(self._go_scan)
        self._tools.scan_image_requested.connect(self._go_scan)
        self._scan.scan_finished.connect(self._go_results)
        self._scan.scan_cancelled.connect(self.show_home)
        if hasattr(self._scan, "paused_changed"):
            self._scan.paused_changed.connect(self._on_scan_paused)
        self._results.new_scan_requested.connect(self.show_home)

        self._tour = None
        QShortcut(QKeySequence(Qt.Key.Key_F1), self, lambda: self.start_tour(resume=False))

        self.show_home()
        self._init_tray()

    # ── Visite guidée (Lumi) ──────────────────────────────────────────────────

    def start_tour(self, resume: bool = True, settings_path=None) -> bool:
        """Open Lumi's guided tour; ``resume`` restarts at the saved step."""
        from app.ui.tutorial import TourOverlay, tour_state

        if self._tour is not None:
            return False
        if self._scan.is_scanning():
            QMessageBox.information(
                self,
                "Visite guidée",
                "La visite guidée sera disponible à la fin de l'analyse en cours.",
            )
            return False
        step = tour_state(settings_path)[1] if resume else 0
        self._tour = TourOverlay(self, settings_path=settings_path, start=step)
        self._tour.start()
        return True

    def maybe_start_tour(self, settings_path=None) -> bool:
        """At start-up: open the tour unless it was finished or skipped."""
        from app.ui.tutorial import should_autostart

        if should_autostart(settings_path):
            return self.start_tour(resume=True, settings_path=settings_path)
        return False

    def tour_closed(self) -> None:
        self._tour = None

    # Used by the tour to find what it explains.
    def sidebar_item(self, idx: int) -> QWidget | None:
        return self._sidebar.item(idx)

    def sidebar_rect(self) -> QRect:
        return QRect(self._sidebar.mapTo(self, QPoint(0, 0)), self._sidebar.size())

    def screen_widget(self, idx: int) -> QWidget:
        return self._stack.widget(idx)

    def current_screen(self) -> int:
        return self._stack.currentIndex()

    def content_rect(self) -> QRect:
        return QRect(self._stack.mapTo(self, QPoint(0, 0)), self._stack.size())

    def show_screen(self, idx: int) -> None:
        if self._stack.currentIndex() == idx:
            return
        if idx == IDX_HOME:
            self.show_home()
        else:
            self._sidebar.set_active(idx)
            self._fade_to(idx)

    # ── Icone de barre des taches ─────────────────────────────────────────────

    def _init_tray(self):
        self._tray = QSystemTrayIcon(self)
        self._tray.setIcon(app_icon())
        self._tray.setToolTip(DISPLAY_VERSION)

        menu = QMenu()
        restore_act = QAction("Restaurer", self)
        restore_act.triggered.connect(self.showNormal)
        restore_act.triggered.connect(self.activateWindow)
        quit_act = QAction("Quitter Lumina", self)
        quit_act.triggered.connect(QApplication.instance().quit)
        menu.addAction(restore_act)
        menu.addSeparator()
        menu.addAction(quit_act)

        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _on_tray_activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self.isVisible():
                self.hide()
            else:
                self.showNormal()
                self.activateWindow()

    # ── Fermeture ─────────────────────────────────────────────────────────────

    def closeEvent(self, event):
        if self._scan.is_scanning():
            self.hide()
            self._tray.showMessage(
                "Lumina",
                "Analyse en cours en arrière-plan. "
                "Utilisez 'Quitter Lumina' dans la barre système pour arrêter.",
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )
            event.ignore()
        else:
            event.accept()
            QApplication.instance().quit()

    # ── Navigation ────────────────────────────────────────────────────────────

    def _on_nav(self, idx: int):
        routes = {
            IDX_HOME:       self.show_home,
            IDX_SD:         lambda: self._show_screen(IDX_SD),
            IDX_PARTITIONS: lambda: self._show_screen(IDX_PARTITIONS),
            IDX_REPAIR:     lambda: self._show_screen(IDX_REPAIR),
            IDX_TOOLS:      lambda: self._show_screen(IDX_TOOLS),
        }
        if handler := routes.get(idx):
            handler()

    def show_home(self):
        self._sidebar.set_active(IDX_HOME)
        self._set_status("Prêt", "ok")
        if self._stack.currentIndex() == IDX_HOME:
            self._home.refresh_disks()
            return
        self._fade_to(IDX_HOME)
        QTimer.singleShot(310, self._home.refresh_disks)

    def _show_screen(self, idx: int):
        self._sidebar.set_active(idx)
        self._fade_to(idx)

    def _go_scan(self, disk: dict):
        dlg = _ScanModeDialog(disk, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        disk["scan_mode"] = dlg.chosen_mode()
        self._scan.start_scan(disk)
        self._sidebar.set_active(IDX_SCAN)
        self._set_status(f"Scan en cours : {disk.get('name', 'disque')}", "accent", blink=True)
        self._fade_to(IDX_SCAN)

    def _go_results(self, files: list):
        self._results.load_results(files)
        self._sidebar.set_active(IDX_RESULTS)
        self._set_status(f"{len(files)} fichier(s) trouvé(s)", "ok")
        self._fade_to(IDX_RESULTS)

    # ── Barre d'état ──────────────────────────────────────────────────────────

    def _set_status(self, text: str, led: str = "ok", blink: bool = False) -> None:
        self._status_lbl.setText(text)
        self._status_led.set_state(led, blink=blink)

    def _on_scan_paused(self, paused: bool) -> None:
        if self._scan.is_scanning():
            self._status_led.set_state("warn" if paused else "accent", blink=not paused)

    # ── Apparence (thème, animations) ─────────────────────────────────────────

    def _show_appearance_menu(self, pos: QPoint) -> None:
        from app.core.settings import load_settings
        from app.ui import palette

        settings = load_settings()
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        theme_menu = menu.addMenu("Thème")
        current = settings.get("theme", "auto")
        for key, label in (("auto", "Comme le système"), ("light", "Clair — Aluminium"),
                           ("dark", "Sombre — Graphite")):
            act = theme_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(current == key)
            act.triggered.connect(lambda _c=False, k=key: self._set_theme(k))
        motion_menu = menu.addMenu("Animations")
        motion = settings.get("reduce_motion", "auto")
        for key, label in (("auto", "Comme le système"), ("on", "Réduites"), ("off", "Normales")):
            act = motion_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(motion == key)
            act.triggered.connect(lambda _c=False, k=key: self._set_motion(k))
        menu.addSeparator()
        info = menu.addAction(
            f"Thème affiché : {'sombre' if palette.IS_DARK else 'clair'}"
            + (" · animations réduites" if reduced_motion() else "")
        )
        info.setEnabled(False)
        menu.exec(pos)

    def _save_setting(self, key: str, value: str) -> bool:
        from app.core.settings import load_settings, save_settings

        settings = load_settings()
        settings[key] = value
        try:
            save_settings(settings)
        except OSError as exc:
            QMessageBox.warning(self, "Apparence", f"Réglage non enregistré : {exc}")
            return False
        return True

    def _set_motion(self, key: str) -> None:
        from app.ui import system_prefs

        if self._save_setting("reduce_motion", key):
            system_prefs.refresh()

    def _set_theme(self, key: str) -> None:
        from app.ui import palette
        from app.ui.system_prefs import resolve_theme

        if not self._save_setting("theme", key):
            return
        if resolve_theme(key) == palette.THEME:
            return
        if self._scan.is_scanning():
            QMessageBox.information(
                self,
                "Apparence",
                "Le nouveau thème sera appliqué au prochain démarrage de Lumina.",
            )
            return
        box = QMessageBox(self)
        box.setWindowTitle("Apparence")
        box.setText("Le nouveau thème s'applique au redémarrage de Lumina.")
        restart = box.addButton("Redémarrer maintenant", QMessageBox.ButtonRole.AcceptRole)
        later = box.addButton("Plus tard", QMessageBox.ButtonRole.RejectRole)
        later.setAutoDefault(False)
        box.exec()
        if box.clickedButton() is restart:
            self._restart()

    def _restart(self) -> None:
        import sys

        from PyQt6.QtCore import QProcess

        if getattr(sys, "frozen", False):
            program, args = sys.executable, sys.argv[1:]
        else:
            program, args = sys.executable, list(sys.argv)
        if QProcess.startDetached(program, args)[0]:
            QApplication.instance().quit()

    # ── Transition de fondu ───────────────────────────────────────────────────

    def _fade_to(self, idx: int):
        if self._stack.currentIndex() == idx and self._stack.graphicsEffect() is None:
            return

        if reduced_motion():
            # No fade: switch at once (and drop a transition still running).
            self._fade_gen += 1
            self._stack.setGraphicsEffect(None)
            self._stack.setCurrentIndex(idx)
            return

        # A new transition can start while the previous one still runs (a scan
        # that ends quickly). Installing the new effect deletes the old one
        # (Qt owns it: never deleteLater() it), its animations stop with it,
        # and the generation check keeps their callbacks from firing late.
        self._fade_gen += 1
        gen = self._fade_gen
        effect = QGraphicsOpacityEffect(self._stack)
        self._stack.setGraphicsEffect(effect)

        fade_out = QPropertyAnimation(effect, b"opacity", self)
        fade_out.setDuration(100)
        fade_out.setStartValue(1.0)
        fade_out.setEndValue(0.0)
        fade_out.setEasingCurve(QEasingCurve.Type.InCubic)

        def _done():
            if gen == self._fade_gen:
                self._stack.setGraphicsEffect(None)

        def _switch():
            if gen != self._fade_gen:
                return
            self._stack.setCurrentIndex(idx)
            fade_in = QPropertyAnimation(effect, b"opacity", self)
            fade_in.setDuration(180)
            fade_in.setStartValue(0.0)
            fade_in.setEndValue(1.0)
            fade_in.setEasingCurve(QEasingCurve.Type.OutCubic)
            fade_in.finished.connect(_done)
            fade_in.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

        fade_out.finished.connect(_switch)
        fade_out.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
