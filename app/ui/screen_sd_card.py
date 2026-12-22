"""
Lumina — écran 3 : cartes SD et périphériques externes.
Les clés USB, cartes mémoire et disques externes branchés, actualisés toutes
les 5 secondes.
"""

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.ui.disk_refresh import DiskListWorker
from app.ui.glyphs import glyph
from app.ui.palette import LINE, MUTED, SURFACE, TEXT
from app.ui.widgets import PAGE_MARGIN, PageHeader, UsageBar, empty_state, icon_tile


def _is_external(disk: dict) -> bool:
    if disk.get("removable"):
        return True
    iface = disk.get("interface", "").lower()
    model = disk.get("model", "").lower()
    return any(x in iface or x in model for x in ("usb", "sd", "removable"))


# ═══════════════════════════════════════════════════════════════════════════════
#  Carte de peripherique externe
# ═══════════════════════════════════════════════════════════════════════════════

class _DeviceCard(QFrame):
    scan_requested = pyqtSignal(dict)

    def __init__(self, disk: dict, parent=None):
        super().__init__(parent)
        self._disk = disk
        self.setObjectName("DeviceCard")
        self.setStyleSheet(
            f"QFrame#DeviceCard {{ background-color: {SURFACE};"
            f" border: 1px solid {LINE}; border-radius: 8px; }}"
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(14)
        lay.addWidget(icon_tile("sd" if "sd" in disk.get("name", "").lower() else "usb", 42))

        info = QVBoxLayout()
        info.setSpacing(4)
        n_lbl = QLabel(disk.get("name", "Périphérique"))
        n_lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 600;")
        total = disk.get("size_gb", 0.0)
        used = disk.get("used_gb", 0.0)
        device = disk.get("device", "")
        size_txt = f"{used:.1f} Go utilisés sur {total:.1f} Go" if used > 0 else f"{total:.1f} Go"
        d_lbl = QLabel(f"{device}  ·  {size_txt}")
        d_lbl.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        info.addWidget(n_lbl)
        info.addWidget(d_lbl)
        if total > 0 and used > 0:
            bar = UsageBar(used / total)
            bar.setMaximumWidth(320)
            info.addWidget(bar)
        lay.addLayout(info, stretch=1)

        scan_btn = QPushButton("Analyser")
        scan_btn.setProperty("primary", True)
        scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        scan_btn.setMinimumWidth(120)
        scan_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        scan_btn.clicked.connect(lambda: self.scan_requested.emit(self._disk))
        lay.addWidget(scan_btn)


# ═══════════════════════════════════════════════════════════════════════════════
#  Ecran carte SD
# ═══════════════════════════════════════════════════════════════════════════════

class SdCardScreen(QWidget):
    disk_selected = pyqtSignal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._disk_worker: DiskListWorker | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = PageHeader(
            "Cartes SD et USB",
            "Clés USB, cartes mémoire, appareils photo et disques externes branchés.",
        )
        self._refresh_btn = QPushButton("Actualiser")
        self._refresh_btn.setIcon(QIcon(glyph("refresh", TEXT, 16)))
        self._refresh_btn.setToolTip("Actualiser la liste")
        self._refresh_btn.clicked.connect(self.refresh)
        header.add_action(self._refresh_btn)
        root.addWidget(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        self._content = QWidget()
        self._layout = QVBoxLayout(self._content)
        self._layout.setContentsMargins(PAGE_MARGIN, 4, PAGE_MARGIN, 24)
        self._layout.setSpacing(10)
        self._layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        scroll.setWidget(self._content)
        root.addWidget(scroll, stretch=1)

        # Auto-actualisation toutes les 5 secondes
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(5000)
        self._auto_timer.timeout.connect(self.refresh)
        self._auto_timer.start()

        self.refresh()

    def refresh(self):
        if self._disk_worker:  # cleared once its last signal is handled
            return

        self._refresh_btn.setEnabled(False)

        self._disk_worker = DiskListWorker(self)
        self._disk_worker.loaded.connect(self._on_disks_loaded)
        self._disk_worker.finished.connect(self._on_disk_worker_finished)
        self._disk_worker.start()

    def _on_disk_worker_finished(self):
        self._refresh_btn.setEnabled(True)
        if self._disk_worker:
            self._disk_worker.deleteLater()
            self._disk_worker = None

    def _on_disks_loaded(self, disks: list, _error: str):
        self._clear_layout()
        self._render_disks([d for d in disks if _is_external(d)])

    def _clear_layout(self):
        while self._layout.count():
            item = self._layout.takeAt(0)
            if w := item.widget():
                w.hide()
                w.deleteLater()

    def _render_disks(self, disks: list):
        if not disks:
            self._layout.addWidget(
                empty_state(
                    "sd",
                    "Aucun périphérique externe",
                    "Branchez une carte SD, une clé USB ou un appareil photo : "
                    "il apparaîtra ici en quelques secondes.",
                )
            )
            return

        for disk in disks:
            card = _DeviceCard(disk)
            card.scan_requested.connect(self.disk_selected)
            self._layout.addWidget(card)

        self._layout.addStretch()
