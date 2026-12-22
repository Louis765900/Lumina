"""
Lumina — écran 0 : accueil.
Les disques à analyser (internes, externes) et les analyses récentes.
"""

import datetime
import json
import os

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.platform import app_dir
from app.ui.disk_refresh import DiskListWorker
from app.ui.glyphs import glyph
from app.ui.palette import HOVER, LINE, MUTED, SUB, TEXT, WARN
from app.ui.titanium import Led, plate_qss
from app.ui.widgets import (
    PAGE_MARGIN,
    Card,
    PageHeader,
    UsageBar,
    badge,
    empty_state,
    icon_tile,
    section_title,
)

_HISTORY_PATH = os.path.join(app_dir(), "logs", "history.json")

# Icones par type de disque
_DTYPE_ICONS = {
    "nvme": "NVMe", "ssd": "SSD", "usb": "USB", "hdd": "HDD", "other": "Disque",
}

_EXTERNAL_MARKERS = (
    " usb ",
    " removable ",
    " sd ",
    " sdxc ",
    " sdhc ",
    " card reader ",
)

# ═══════════════════════════════════════════════════════════════════════════════
#  Helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _disk_type(disk: dict) -> str:
    iface = disk.get("interface", "").lower()
    model = disk.get("model", "").lower()
    if disk.get("removable") or _has_external_marker(iface, model):
        return "usb"
    if "nvme" in iface or "nvme" in model:
        return "nvme"
    if "ssd" in model:
        return "ssd"
    if any(x in iface or x in model for x in ("sata", "hdd", "ide")):
        return "hdd"
    return "other"


def _is_external(disk: dict) -> bool:
    if disk.get("removable"):
        return True
    iface = disk.get("interface", "").lower()
    model = disk.get("model", "").lower()
    return _has_external_marker(iface, model)


def _has_external_marker(*parts: str) -> bool:
    text = " ".join(parts)
    normalized = f" {text.replace('-', ' ').replace('_', ' ').lower()} "
    return "microsd" in normalized or any(
        marker in normalized for marker in _EXTERNAL_MARKERS
    )


# ═══════════════════════════════════════════════════════════════════════════════
#  Carte disque
# ═══════════════════════════════════════════════════════════════════════════════


class DiskCard(QFrame):
    clicked = pyqtSignal(dict)

    W, H = 300, 128

    def __init__(self, disk: dict, parent=None):
        super().__init__(parent)
        self._disk = disk
        self.setObjectName("DiskCard")
        self.setFixedSize(self.W, self.H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet(plate_qss("DiskCard", hover=True))
        self.setAccessibleName(disk.get("name", "Disque"))
        self.setAccessibleDescription("Entrée : analyser ce disque")

        dtype = _disk_type(disk)
        total = disk.get("size_gb", 0.0)
        used = disk.get("used_gb", 0.0)
        frac = (used / total) if total > 0 else 0.0
        responding = disk.get("responding", True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(icon_tile("usb" if dtype == "usb" else "disk", 40))
        info = QVBoxLayout()
        info.setSpacing(2)
        full_name = disk.get("name", "Disque")
        name = full_name if len(full_name) <= 30 else full_name[:28] + "…"
        n_lbl = QLabel(name)
        n_lbl.setToolTip(full_name)
        n_lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 600;")
        detail = disk.get("device", "")
        fs = disk.get("model", "")
        if fs and len(fs) < 24:
            detail = f"{detail}  ·  {fs}" if detail else fs
        d_lbl = QLabel(detail)
        d_lbl.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        info.addWidget(n_lbl)
        info.addWidget(d_lbl)
        top.addLayout(info, stretch=1)
        tag_col = QVBoxLayout()
        tag_col.setSpacing(6)
        tag_col.addWidget(
            badge(_DTYPE_ICONS.get(dtype, "Disque"), "neutral"),
            alignment=Qt.AlignmentFlag.AlignRight,
        )
        # Lamp: green when the disk answered, amber when it did not.
        lamp = Led("ok" if responding else "warn", 11)
        lamp.setToolTip("Le disque répond" if responding else "Le disque ne répond pas")
        tag_col.addWidget(lamp, alignment=Qt.AlignmentFlag.AlignRight)
        tag_col.addStretch()
        top.addLayout(tag_col)
        lay.addLayout(top)
        lay.addStretch()

        if not responding:
            warn = QLabel("Ce disque ne répond pas")
            warn.setStyleSheet(f"color: {WARN}; font-size: 12px; font-weight: 600;")
            lay.addWidget(warn)
        else:
            lay.addWidget(UsageBar(frac))
            stats = QHBoxLayout()
            vol = f"{used:.1f} Go utilisés sur {total:.1f} Go" if used > 0 else f"{total:.1f} Go"
            v_lbl = QLabel(vol)
            v_lbl.setStyleSheet(f"color: {SUB}; font-size: 12px;")
            p_lbl = QLabel(f"{int(frac * 100)} %")
            p_lbl.setStyleSheet(f"color: {TEXT}; font-size: 12px; font-weight: 600;")
            stats.addWidget(v_lbl)
            stats.addStretch()
            stats.addWidget(p_lbl)
            lay.addLayout(stats)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._disk)
        super().mousePressEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self._disk)
            return
        super().keyPressEvent(e)


# ═══════════════════════════════════════════════════════════════════════════════
#  Ligne d'historique de scan
# ═══════════════════════════════════════════════════════════════════════════════


class _HistoryRow(QFrame):
    reload_requested = pyqtSignal(list)

    def __init__(self, entry: dict, last: bool = False, parent=None):
        super().__init__(parent)
        self._entry = entry
        self._can_reload = bool(entry.get("scan_file") and os.path.isfile(entry["scan_file"]))
        self.setObjectName("HistoryRow")
        self.setFixedHeight(56)
        border = "" if last else f"border-bottom: 1px solid {LINE};"
        self.setStyleSheet(
            f"QFrame#HistoryRow {{ background: transparent; border: none; {border} }}"
            + (f"QFrame#HistoryRow:hover {{ background-color: {HOVER}; }}" if self._can_reload else "")
        )
        if self._can_reload:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 12, 0)
        lay.setSpacing(12)

        ico = QLabel()
        ico.setPixmap(glyph("report", SUB, 18))
        lay.addWidget(ico)

        col = QVBoxLayout()
        col.setSpacing(1)
        device = entry.get("device", "-")
        short = os.path.basename(device.rstrip("\\/")) or device
        dev_lbl = QLabel(short)
        dev_lbl.setToolTip(device)
        dev_lbl.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 600;")
        date_lbl = QLabel(_when(entry.get("date", "")))
        date_lbl.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        col.addWidget(dev_lbl)
        col.addWidget(date_lbl)
        lay.addLayout(col, stretch=1)

        if entry.get("simulated"):
            lay.addWidget(badge("simulation", "warn"))
        n = entry.get("file_count", 0)
        count = QLabel(f"{n} fichier{'s' if n != 1 else ''}")
        count.setStyleSheet(f"color: {SUB}; font-size: 13px;")
        lay.addWidget(count)

        if self._can_reload:
            open_btn = QPushButton("Ouvrir")
            open_btn.setProperty("flat", True)
            open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            open_btn.clicked.connect(self._reload)
            lay.addWidget(open_btn)

    def _reload(self) -> None:
        try:
            with open(self._entry["scan_file"], encoding="utf-8") as fh:
                files = json.load(fh)
        except Exception:
            return
        self.reload_requested.emit(files)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._can_reload:
            self._reload()
        super().mousePressEvent(e)


def _when(iso: str) -> str:
    try:
        dt = datetime.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return iso or "-"
    diff = datetime.datetime.now() - dt
    if diff.days == 0:
        hours = diff.seconds // 3600
        if hours == 0:
            minutes = diff.seconds // 60
            return "À l'instant" if minutes < 2 else f"Il y a {minutes} min"
        return f"Il y a {hours} h"
    if diff.days == 1:
        return f"Hier à {dt.strftime('%H:%M')}"
    return dt.strftime("%d/%m/%Y à %H:%M")


# ═══════════════════════════════════════════════════════════════════════════════
#  Écran d'accueil
# ═══════════════════════════════════════════════════════════════════════════════


class HomeScreen(QWidget):
    disk_selected          = pyqtSignal(dict)
    scenario_selected      = pyqtSignal(str)
    history_scan_requested = pyqtSignal(list)

    COLUMNS = 3

    def __init__(self, parent=None):
        super().__init__(parent)
        self._disk_worker: DiskListWorker | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = PageHeader(
            "Disques",
            "Choisissez le disque, la clé USB ou la carte mémoire où se trouvaient vos fichiers.",
        )
        self._refresh_btn = QPushButton("Actualiser")
        self._refresh_btn.setIcon(_icon("refresh"))
        self._refresh_btn.setToolTip("Actualiser la liste des disques")
        self._refresh_btn.clicked.connect(self.refresh_disks)
        header.add_action(self._refresh_btn)
        root.addWidget(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        self._content = QWidget()
        self._layout = QVBoxLayout(self._content)
        self._layout.setContentsMargins(PAGE_MARGIN, 4, PAGE_MARGIN, 24)
        self._layout.setSpacing(12)

        scroll.setWidget(self._content)
        root.addWidget(scroll, stretch=1)

        self.refresh_disks()

    # ── Actualisation ─────────────────────────────────────────────────────────

    def refresh_disks(self):
        if self._disk_worker and self._disk_worker.isRunning():
            return

        self._refresh_btn.setEnabled(False)
        self._refresh_btn.setText("Recherche…")
        self._clear_layout()
        self._layout.addWidget(
            empty_state("disk", "Recherche des disques…", "Lumina interroge les disques branchés.", busy=True)
        )

        self._disk_worker = DiskListWorker(self)
        self._disk_worker.loaded.connect(self._on_disks_loaded)
        self._disk_worker.finished.connect(self._on_disk_worker_finished)
        self._disk_worker.start()

    def _on_disk_worker_finished(self):
        self._refresh_btn.setEnabled(True)
        self._refresh_btn.setText("Actualiser")
        if self._disk_worker:
            self._disk_worker.deleteLater()
            self._disk_worker = None

    def _on_disks_loaded(self, disks: list, error: str):
        self._clear_layout()
        self._render_disks(disks, error)

    def _clear_layout(self):
        while self._layout.count():
            item = self._layout.takeAt(0)
            if w := item.widget():
                w.hide()
                w.deleteLater()

    def _render_disks(self, disks: list, error: str = ""):
        internal = [d for d in disks if not _is_external(d)]
        external = [d for d in disks if _is_external(d)]

        delay = 0
        if error:
            self._add_disk_message("Aucun disque détecté", f"Erreur de détection : {error}")
        elif not disks:
            self._add_disk_message(
                "Aucun disque détecté",
                "Branchez un disque, une clé USB ou une carte SD, puis cliquez sur Actualiser.",
            )
        if internal:
            self._add_disk_section("Disques internes", internal, delay)
            delay += len(internal)
        if external:
            self._add_disk_section("Disques externes et clés USB", external, delay)
            delay += len(external)

        self._add_history()
        self._layout.addStretch()

    # ── Sections ──────────────────────────────────────────────────────────────

    def _add_disk_message(self, title: str, detail: str):
        self._layout.addWidget(empty_state("disk", title, detail))

    def _add_disk_section(self, title: str, disks: list, delay_start: int):
        self._layout.addSpacing(4)
        self._layout.addWidget(section_title(title))
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        for i, disk in enumerate(disks):
            card = DiskCard(disk)
            card.clicked.connect(self.disk_selected)
            grid.addWidget(
                self._fade_wrap(card, (delay_start + i) * 50),
                i // self.COLUMNS,
                i % self.COLUMNS,
            )
        grid.setColumnStretch(self.COLUMNS, 1)
        self._layout.addWidget(grid_host)

    def _add_history(self):
        try:
            with open(_HISTORY_PATH, encoding="utf-8") as fh:
                history: list[dict] = json.load(fh)
        except Exception:
            return
        if not history:
            return

        self._layout.addSpacing(8)
        self._layout.addWidget(section_title("Analyses récentes"))
        panel = Card(name="HomeHistoryPanel")
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        entries = history[:5]
        for i, entry in enumerate(entries):
            row_w = _HistoryRow(entry, last=i == len(entries) - 1)
            row_w.reload_requested.connect(self.history_scan_requested)
            col.addWidget(row_w)
        self._layout.addWidget(panel)

    @staticmethod
    def _fade_wrap(widget: QWidget, delay_ms: int) -> QWidget:
        """Cards appear at once. (A fade per card put a second opacity effect
        under the one of the screen transition: Qt paints that badly.)"""
        return widget


def _icon(name: str):
    from PyQt6.QtGui import QIcon

    return QIcon(glyph(name, TEXT, 16))
