"""
Lumina — écran 4 : partitions.
Affiche les partitions detectees (DiskDetector, en arriere-plan) et des outils
de gestion. Aucune requete disque dans le thread de l'interface : un vieux
disque qui ne repond pas bloquait tout Lumina au demarrage.
"""

from dataclasses import dataclass

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.ui.disk_refresh import DiskListWorker
from app.ui.palette import ERR, LINE, MUTED, OK, SUB, TEXT, WARN
from app.ui.widgets import PAGE_MARGIN, Card, PageHeader, UsageBar, badge, icon_tile, section_title


def _fmt_gb(n_bytes: int) -> str:
    return f"{n_bytes / (1024**3):.1f} Go"


# ═══════════════════════════════════════════════════════════════════════════════
#  Ligne de partition
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class _Part:
    device: str
    mountpoint: str
    fstype: str
    opts: str
    total: int
    used: int
    responding: bool = True

    @property
    def free(self) -> int:
        return max(0, self.total - self.used)

    @property
    def percent(self) -> float:
        return (self.used / self.total * 100) if self.total > 0 else 0.0

    @classmethod
    def from_disk(cls, d: dict) -> "_Part":
        device = str(d.get("device") or "")
        mount = str(d.get("mountpoint") or (device + "\\" if device.endswith(":") else device))
        return cls(
            device=device,
            mountpoint=mount,
            fstype=str(d.get("fs") or ""),
            opts="amovible" if d.get("interface") == "USB" else "fixe",
            total=int(d.get("size_bytes") or 0),
            used=int(d.get("used_bytes") or 0),
            responding=d.get("responding") is not False,
        )


class _PartRow(QFrame):
    def __init__(self, part, parent=None):
        super().__init__(parent)
        self.setObjectName("PartRow")
        self.setStyleSheet(
            "QFrame#PartRow { background-color: #FFFFFF;"
            f" border: 1px solid {LINE}; border-radius: 8px; }}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(14)

        is_sys = part.mountpoint in ("C:\\", "/")
        lay.addWidget(icon_tile("partitions", 40))

        col = QVBoxLayout()
        col.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        d = QLabel(part.device)
        d.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 600;")
        top.addWidget(d)
        top.addWidget(badge("Système" if is_sys else "Données", "accent" if is_sys else "neutral"))
        top.addStretch()
        col.addLayout(top)
        m = QLabel(f"{part.mountpoint}  ·  {part.fstype or 'système de fichiers inconnu'}")
        m.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        col.addWidget(m)
        lay.addLayout(col, stretch=1)

        right = QVBoxLayout()
        right.setSpacing(6)
        if not part.responding:
            sz_txt, pct_txt, pct_col, frac = "Ne répond pas", "—", ERR, 0.0
        elif part.total > 0:
            pct = part.percent
            sz_txt = f"{_fmt_gb(part.free)} libres sur {_fmt_gb(part.total)}"
            pct_col = ERR if pct > 90 else (WARN if pct > 75 else OK)
            pct_txt = f"{pct:.0f} %"
            frac = pct / 100
        else:
            sz_txt, pct_txt, pct_col, frac = "Accès refusé", "—", MUTED, 0.0
        stat_row = QHBoxLayout()
        sz = QLabel(sz_txt)
        sz.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        p = QLabel(pct_txt)
        p.setStyleSheet(f"color: {pct_col}; font-size: 12px; font-weight: 600;")
        stat_row.addWidget(sz)
        stat_row.addStretch()
        stat_row.addWidget(p)
        right.addLayout(stat_row)
        bar = UsageBar(frac, ERR if frac > 0.9 else (WARN if frac > 0.75 else "#1E66B5"))
        right.addWidget(bar)
        holder = QWidget()
        holder.setFixedWidth(260)
        holder.setLayout(right)
        lay.addWidget(holder)

        info_btn = QPushButton("Détails")
        info_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        info_btn.clicked.connect(lambda: _PartDetailDialog(part, self).exec())
        lay.addWidget(info_btn)


# ═══════════════════════════════════════════════════════════════════════════════
#  Détails d'une partition
# ═══════════════════════════════════════════════════════════════════════════════


class _PartDetailDialog(QDialog):
    def __init__(self, part, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Partition {part.device}")
        self.setMinimumWidth(440)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(14)

        title_lbl = QLabel(part.device)
        title_lbl.setStyleSheet(f"color: {TEXT}; font-size: 17px; font-weight: 600;")
        root.addWidget(title_lbl)

        if not part.responding:
            total_str = used_str = free_str = pct_str = "Ne répond pas"
        elif part.total > 0:
            total_str = _fmt_gb(part.total)
            used_str = _fmt_gb(part.used)
            free_str = _fmt_gb(part.free)
            pct_str = f"{part.percent:.1f} %"
        else:
            total_str = used_str = free_str = pct_str = "Accès refusé"

        rows = [
            ("Périphérique", part.device),
            ("Point de montage", part.mountpoint),
            ("Système de fichiers", part.fstype or "inconnu"),
            ("Type", part.opts or "—"),
            ("Taille totale", total_str),
            ("Espace utilisé", used_str),
            ("Espace libre", free_str),
            ("Utilisation", pct_str),
        ]

        table = Card(name="PartDetail")
        grid = QVBoxLayout(table)
        grid.setContentsMargins(16, 8, 16, 8)
        grid.setSpacing(0)
        for label, value in rows:
            row_l = QHBoxLayout()
            lbl = QLabel(label)
            lbl.setFixedWidth(170)
            lbl.setStyleSheet(f"color: {MUTED}; font-size: 13px; padding: 6px 0px;")
            val = QLabel(value)
            val.setWordWrap(True)
            val.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 500;")
            row_l.addWidget(lbl)
            row_l.addWidget(val, stretch=1)
            grid.addLayout(row_l)
        root.addWidget(table)

        close_btn = QPushButton("Fermer")
        close_btn.setDefault(True)
        close_btn.clicked.connect(self.accept)
        root.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)


# ═══════════════════════════════════════════════════════════════════════════════
#  Ecran partitions
# ═══════════════════════════════════════════════════════════════════════════════

class PartitionsScreen(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(
            PageHeader("Partitions", "Les volumes vus par le système, leur taille et leur remplissage.")
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        cw = QWidget()
        lay = QVBoxLayout(cw)
        lay.setContentsMargins(PAGE_MARGIN, 4, PAGE_MARGIN, 24)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        lay.addWidget(section_title("Volumes détectés"))
        self._parts_lay = QVBoxLayout()
        self._parts_lay.setSpacing(10)
        lay.addLayout(self._parts_lay)
        self._parts_msg = QLabel("Recherche des partitions…")
        self._parts_msg.setStyleSheet(f"color: {SUB}; font-size: 13px;")
        self._parts_lay.addWidget(self._parts_msg)
        self._disk_worker: DiskListWorker | None = DiskListWorker(self)
        self._disk_worker.loaded.connect(self._on_parts_loaded)
        self._disk_worker.finished.connect(self._disk_worker.deleteLater)
        self._disk_worker.start()

        lay.addStretch()
        scroll.setWidget(cw)
        root.addWidget(scroll, stretch=1)

    def _on_parts_loaded(self, disks: list, error: str) -> None:
        self._disk_worker = None
        parts = [_Part.from_disk(d) for d in disks if d.get("kind", "logical") == "logical"]
        if not parts:
            self._parts_msg.setText("Impossible de lister les partitions.")
            self._parts_msg.setStyleSheet(f"color: {ERR}; font-size: 13px;")
            return
        self._parts_msg.hide()
        for part in parts:
            self._parts_lay.addWidget(_PartRow(part))
