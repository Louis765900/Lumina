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
    BG,
    LINE,
    MUTED,
    SIDEBAR,
    SUB,
    SURFACE,
    TEXT,
    TEXT2,
)
from app.ui.screen_home import HomeScreen
from app.ui.screen_partitions import PartitionsScreen
from app.ui.screen_repair import RepairScreen
from app.ui.screen_results import ResultsScreen
from app.ui.screen_scan import ScanScreen
from app.ui.screen_sd_card import SdCardScreen
from app.ui.screen_tools import ToolsScreen

# ── Indices des écrans ────────────────────────────────────────────────────────
IDX_HOME       = 0
IDX_SCAN       = 1
IDX_RESULTS    = 2
IDX_SD         = 3
IDX_PARTITIONS = 4
IDX_REPAIR     = 5
IDX_TOOLS      = 6

_HOVER_NAV = "#E3E7EC"


# ═══════════════════════════════════════════════════════════════════════════════
#  Barre latérale
# ═══════════════════════════════════════════════════════════════════════════════


class NavItem(QWidget):
    """One line of the navigation column: icon + label, a blue bar when active."""

    clicked = pyqtSignal(int)

    def __init__(self, icon: str, label: str, idx: int, parent=None):
        super().__init__(parent)
        self._idx = idx
        self._icon = icon
        self._active = False
        self._hover = False

        self.setFixedHeight(38)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 0, 10, 0)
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
        self._refresh()

    def _refresh(self):
        color = ACCENT if self._active else SUB
        self._ico.setPixmap(glyph(self._icon, color, 19))
        weight = 600 if self._active else 500
        text = ACCENT if self._active else TEXT2
        self._lbl.setStyleSheet(
            f"color: {text}; font-size: 13px; font-weight: {weight}; background: transparent;"
        )
        self.update()

    def paintEvent(self, e):
        if not (self._active or self._hover):
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 1.5, -0.5, -1.5)
        if self._active:
            p.setPen(QColor(ACCENT_SOFT2))
            p.setBrush(QColor(ACCENT_SOFT))
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(_HOVER_NAV))
        p.drawRoundedRect(rect, 6, 6)
        if self._active:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ACCENT))
            h = 16
            p.drawRoundedRect(QRectF(3, (self.height() - h) / 2, 3, h), 1.5, 1.5)
        p.end()

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._idx)
        super().mousePressEvent(e)


class Sidebar(QWidget):
    nav_requested = pyqtSignal(int)
    tour_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("LuminaSidebar")
        self.setFixedWidth(232)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QWidget#LuminaSidebar {{ background-color: {SIDEBAR};"
            f" border-right: 1px solid {LINE}; }}"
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
        name.setStyleSheet(f"color: {TEXT}; font-size: 16px; font-weight: 700;")
        tag = QLabel("Récupération de données")
        tag.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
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
        root.addWidget(self.tour_item)
        root.addSpacing(8)

        ver = QLabel(DISPLAY_VERSION)
        ver.setContentsMargins(12, 0, 0, 0)
        ver.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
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
            f"color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 0.6px;"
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
                f"color: {ACCENT}; background: {ACCENT_SOFT}; border: 1px solid {ACCENT_SOFT2};"
                "border-radius: 4px; padding: 1px 6px; font-size: 11px; font-weight: 600;"
            )
            top.addWidget(b)
        lay.addLayout(top)
        body = QLabel(desc)
        body.setWordWrap(True)
        body.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        lay.addWidget(body)
        lay.addStretch()
        self.toggled.connect(self._restyle)
        self._restyle(False)

    def _restyle(self, on: bool):
        border = ACCENT if on else LINE
        bg = ACCENT_SOFT if on else SURFACE
        self.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; border: {2 if on else 1}px solid {border};"
            " border-radius: 8px; text-align: left; padding: 0px; }"
            f"QPushButton:hover {{ border: {2 if on else 1}px solid {ACCENT}; }}"
        )
        self._ico.setPixmap(glyph(self._icon_name, ACCENT if on else SUB, 22))
        self._title.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 600;")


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
            f"QFrame#LuminaStatus {{ background-color: {SURFACE}; border-top: 1px solid {LINE}; }}"
        )
        sb_row = QHBoxLayout(status_bar)
        sb_row.setContentsMargins(14, 0, 14, 0)
        sb_row.setSpacing(0)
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
        self._scan.scan_finished.connect(
            lambda files: self._go_results(files, self._scan.notices)
        )
        self._scan.scan_cancelled.connect(self.show_home)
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
        self._status_lbl.setText("Prêt")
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
        self._status_lbl.setText(f"Scan en cours : {disk.get('name', 'disque')}")
        self._fade_to(IDX_SCAN)

    def _go_results(self, files: list, notices: list[str] | None = None):
        self._results.load_results(files, notices)
        self._sidebar.set_active(IDX_RESULTS)
        self._status_lbl.setText(f"{len(files)} fichier(s) trouvé(s)")
        self._fade_to(IDX_RESULTS)

    # ── Transition de fondu ───────────────────────────────────────────────────

    def _fade_to(self, idx: int):
        if self._stack.currentIndex() == idx and self._stack.graphicsEffect() is None:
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
