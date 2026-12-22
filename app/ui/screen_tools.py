"""
Lumina — écran 6 : outils avancés.
Image disque, rapport S.M.A.R.T., réparation de fichiers, nettoyage des journaux.
"""

import logging
import pathlib
import shutil
import sys

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.platform import log_dir
from app.core.recovery import ensure_lumina_log
from app.modules import is_module_enabled
from app.ui.disk_refresh import start_and_keep
from app.ui.palette import ERR, LINE, MUTED, OK, SUB, SURFACE2, TEXT, WARN
from app.ui.widgets import PAGE_MARGIN, Card, PageHeader, badge, icon_tile

_TOOL_ICONS = {
    "launch_imaging": "disk",
    "launch_smart": "pulse",
    "purge_logs": "report",
    "launch_repair": "image",
}

# Outils — (title, desc, badge, available, detail, action_id|None)
_TOOLS = [
    (
        "Créer une image disque",
        "Copiez un disque ancien ou fragile une seule fois, puis analysez la copie.",
        "Sauvegarde",
        True,
        "Copie complète du disque, secteur par secteur, vers un fichier .img.\n\n"
        "- Recommandé pour les disques anciens, lents ou qui font du bruit\n"
        "- Le disque est lu une seule fois ; les analyses se font sur la copie\n"
        "- Les secteurs illisibles sont sautés puis retentés un par un à la fin\n"
        "- Arrêt et reprise possibles à tout moment (carte de progression .map.json)\n"
        "- Fonctionne aussi pour les disques sans lettre de lecteur",
        "launch_imaging",
    ),
    (
        "Analyseur hexadécimal",
        "Explorez le contenu brut de votre disque octet par octet.",
        "Avancé",
        False,
        "Ouvre une vue hexadécimale du disque sélectionné.\n\n"
        "- Parcourez les secteurs bruts (512 o / 4096 o)\n"
        "- Recherchez des signatures de fichiers (magic bytes)\n"
        "- Identifiez les tables de partition MBR/GPT\n"
        "- Exportez des plages de secteurs en fichier binaire",
        None,
    ),
    (
        "Rapport S.M.A.R.T.",
        "Consultez les indicateurs de santé de votre disque dur.",
        "Diagnostic",
        True,
        "Lit les attributs S.M.A.R.T. directement depuis le firmware du disque.\n\n"
        "- État général (OK / Dégradé / Critique)\n"
        "- Modèle, numéro de série, révision firmware\n"
        "- Interface (SATA, NVMe, USB...) et capacité\n"
        "- Nombre de partitions et type de média\n"
        "- Alerte prédictive de panne imminente",
        "launch_smart",
    ),
    (
        "Effacer les logs",
        "Supprimez lumina.log, l'historique et les rapports de scan.",
        "Maintenance",
        True,
        "Purge complète des fichiers de log Lumina.\n\n"
        "- Vide logs/lumina.log\n"
        "- Réinitialise logs/history.json à []\n"
        "- Supprime tous les logs/scan_*.json orphelins\n"
        "- Demande confirmation avant toute action",
        "purge_logs",
    ),
    (
        "Réparation de fichiers",
        "Reconstruisez des JPEG ou MP4 corrompus.",
        "Réparation",
        True,
        "Répare les fichiers média endommagés dont les marqueurs sont absents "
        "ou mal placés.\n\n"
        "- JPEG : restauration des marqueurs SOI/EOI manquants\n"
        "- JPEG : nettoyage des octets parasites avant le marqueur de début\n"
        "- JPEG : vérification des longueurs de segment\n"
        "- MP4/MOV : reordonnancement moov/mdat (fast-start)\n"
        "- MP4/MOV : détection des atomes invalides ou tronqués\n"
        "- Diagnostic en lecture seule avant écriture",
        "launch_repair",
    ),
    (
        "Récupération NAS",
        "Récupérez des données depuis un NAS (RAID 0, 1, 5, 6).",
        "Réseau",
        False,
        "Reconstruit les volumes RAID logiciels pour accéder aux données.\n\n"
        "- Supporte RAID 0, 1, 5, 6 et JBOD\n"
        "- Compatible Synology, QNAP, Netgear\n"
        "- Recalcule la parité pour les matrices dégradées\n"
        "- Monte le volume virtuel pour une récupération normale",
        None,
    ),
    (
        "Récupération Linux/macOS",
        "Lisez les partitions ext4, Btrfs, APFS et HFS+.",
        "Cross-OS",
        False,
        "Accède aux systèmes de fichiers non-Windows depuis Lumina.\n\n"
        "- Lecture ext2 / ext3 / ext4 (Linux)\n"
        "- Lecture Btrfs avec support des instantanés\n"
        "- Lecture APFS et HFS+ (macOS)\n"
        "- Récupération sur Time Machine et partitions Boot Camp",
        None,
    ),
    (
        "Récupération chiffrée",
        "Récupérez des données sur des volumes BitLocker ou VeraCrypt.",
        "Sécurité",
        False,
        "Déchiffre à la volée pour permettre la récupération de fichiers.\n\n"
        "- BitLocker (mot de passe ou clé de récupération 48 chiffres)\n"
        "- VeraCrypt (volume standard et volume caché)\n"
        "- La clé n'est jamais stockée sur disque\n"
        "- Compatible avec les disques partiellement corrompus",
        None,
    ),
    (
        "Récupération Cloud",
        "Synchronisez et récupérez depuis OneDrive, Google Drive, etc.",
        "Cloud",
        False,
        "Restaure des fichiers supprimés ou écrasés depuis les services cloud.\n\n"
        "- OneDrive, Google Drive, Dropbox, iCloud\n"
        "- Accède à la corbeille et à l'historique de versions\n"
        "- Télécharge directement vers un dossier local\n"
        "- Fonctionne même si le client de synchronisation est désinstallé",
        None,
    ),
]


# ═══════════════════════════════════════════════════════════════════════════════
#  Popup d'information
# ═══════════════════════════════════════════════════════════════════════════════


class _InfoDialog(QDialog):
    def __init__(self, title: str, detail: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setFixedWidth(460)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(f"color: {TEXT}; font-size: 16px; font-weight: 600;")
        root.addWidget(title_lbl)

        detail_lbl = QLabel(detail)
        detail_lbl.setWordWrap(True)
        detail_lbl.setStyleSheet(f"color: {SUB}; font-size: 13px;")
        root.addWidget(detail_lbl)

        close_btn = QPushButton("Fermer")
        close_btn.setDefault(True)
        close_btn.clicked.connect(self.accept)
        root.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)


# ═══════════════════════════════════════════════════════════════════════════════
#  Worker wmic (QThread)
# ═══════════════════════════════════════════════════════════════════════════════


class _SmartWorker(QThread):
    result = pyqtSignal(list)
    error = pyqtSignal(str)

    def run(self):
        try:
            from app.modules.disk_health import collect_disk_health

            self.result.emit(collect_disk_health())
        except Exception as exc:
            self.error.emit(str(exc))


# ═══════════════════════════════════════════════════════════════════════════════
#  Dialogue S.M.A.R.T.
# ═══════════════════════════════════════════════════════════════════════════════


class _SmartDialog(QDialog):
    def __init__(self, disks: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Rapport S.M.A.R.T.")
        self.resize(640, 520)
        self._disks = disks

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(14)

        hdr_row = QHBoxLayout()
        title = QLabel("Santé des disques")
        title.setStyleSheet(f"color: {TEXT}; font-size: 17px; font-weight: 600;")
        hdr_row.addWidget(title)
        hdr_row.addStretch()

        if len(disks) > 1:
            self._combo = QComboBox()
            self._combo.setMinimumWidth(260)
            for d in disks:
                self._combo.addItem(d.get("Caption", "—"))
            self._combo.currentIndexChanged.connect(self._show_disk)
            hdr_row.addWidget(self._combo)
        else:
            self._combo = None
        root.addLayout(hdr_row)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._content_widget = QWidget()
        self._content_lay = QVBoxLayout(self._content_widget)
        self._content_lay.setContentsMargins(0, 0, 0, 0)
        self._content_lay.setSpacing(10)
        self._scroll.setWidget(self._content_widget)
        root.addWidget(self._scroll, stretch=1)

        close_btn = QPushButton("Fermer")
        close_btn.setDefault(True)
        close_btn.clicked.connect(self.accept)
        root.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)

        self._show_disk(0)

    def _show_disk(self, idx: int):
        while self._content_lay.count():
            item = self._content_lay.takeAt(0)
            if w := item.widget():
                w.hide()
                w.deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

        if not self._disks or idx >= len(self._disks):
            return
        disk = self._disks[idx]

        status = disk.get("Status", "Unknown") or "Unknown"
        ok = status.upper() == "OK"
        failing = "FAIL" in status.upper()
        s_col = OK if ok else (ERR if failing else WARN)

        banner = Card(name="SmartBanner")
        ban_lay = QHBoxLayout(banner)
        ban_lay.setContentsMargins(16, 14, 16, 14)
        ban_lay.setSpacing(12)
        ban_lay.addWidget(icon_tile("pulse", 40, s_col, SURFACE2))
        col = QVBoxLayout()
        col.setSpacing(2)
        lbl_top = QLabel("État S.M.A.R.T.")
        lbl_top.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        lbl_val = QLabel(status)
        lbl_val.setStyleSheet(f"color: {s_col}; font-size: 17px; font-weight: 600;")
        col.addWidget(lbl_top)
        col.addWidget(lbl_val)
        ban_lay.addLayout(col)
        ban_lay.addStretch()
        predict = disk.get("PredictFailure", "")
        if predict and predict.upper() == "TRUE":
            ban_lay.addWidget(badge("Panne imminente prédite", "err"))
        self._content_lay.addWidget(banner)

        size_bytes = int(disk.get("Size", 0) or 0)
        size_str = f"{size_bytes / (1024**3):.1f} Go" if size_bytes else "—"

        props = [
            ("Modèle", disk.get("Caption", "—") or "—"),
            ("Numéro de série", disk.get("SerialNumber", "—") or "—"),
            ("Interface", disk.get("InterfaceType", "—") or "—"),
            ("Capacité", size_str),
            ("Type de média", disk.get("MediaType", "—") or "—"),
            ("Révision firmware", disk.get("FirmwareRevision", "—") or "—"),
            ("Partitions", disk.get("Partitions", "—") or "—"),
        ]

        table = Card(name="SmartProps")
        grid = QGridLayout(table)
        grid.setContentsMargins(16, 10, 16, 10)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(0)
        for i, (label, value) in enumerate(props):
            lbl_h = QLabel(label)
            lbl_h.setStyleSheet(f"color: {MUTED}; font-size: 13px; padding: 7px 0px;")
            lbl_v = QLabel(str(value))
            lbl_v.setWordWrap(True)
            lbl_v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lbl_v.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 500;")
            grid.addWidget(lbl_h, i, 0)
            grid.addWidget(lbl_v, i, 1)
        grid.setColumnStretch(1, 1)
        self._content_lay.addWidget(table)
        self._content_lay.addStretch()

    @staticmethod
    def _clear_layout(layout):
        while layout.count():
            item = layout.takeAt(0)
            if w := item.widget():
                w.deleteLater()


# ═══════════════════════════════════════════════════════════════════════════════
#  Carte d'outil
# ═══════════════════════════════════════════════════════════════════════════════


class _ToolCard(QFrame):
    def __init__(
        self,
        title: str,
        desc: str,
        badge_text: str,
        available: bool = False,
        action=None,
        detail: str = "",
        parent=None,
        button_text: str = "Ouvrir",
        icon: str = "tools",
    ):
        super().__init__(parent)
        self.setObjectName("ToolCard")
        self.setStyleSheet(
            "QFrame#ToolCard {"
            "  background-color: #FFFFFF;"
            f"  border: 1px solid {LINE};"
            "  border-radius: 8px;"
            "}"
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(14)
        lay.addWidget(icon_tile(icon, 42))

        txt = QVBoxLayout()
        txt.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(8)
        t = QLabel(title)
        t.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 600;")
        top.addWidget(t)
        top.addWidget(badge(badge_text, "neutral"))
        top.addStretch()
        txt.addLayout(top)
        d = QLabel(desc)
        d.setWordWrap(True)
        d.setStyleSheet(f"color: {SUB}; font-size: 13px;")
        txt.addWidget(d)
        lay.addLayout(txt, stretch=1)

        info_btn = QPushButton("En savoir plus")
        info_btn.setProperty("flat", True)
        info_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        info_btn.clicked.connect(
            lambda checked, ti=title, de=detail: _InfoDialog(ti, de, self).exec()
        )
        lay.addWidget(info_btn)

        btn = QPushButton(button_text)
        btn.setMinimumWidth(96)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if available:
            btn.clicked.connect(action)
        else:
            btn.setEnabled(False)
        lay.addWidget(btn)


# ═══════════════════════════════════════════════════════════════════════════════
#  Ecran outils
# ═══════════════════════════════════════════════════════════════════════════════

ensure_lumina_log()
_log = logging.getLogger("lumina.recovery")
_LOGS_DIR = pathlib.Path(log_dir())


class ToolsScreen(QWidget):
    scan_image_requested = pyqtSignal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._smart_worker: _SmartWorker | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(
            PageHeader(
                "Outils avancés",
                "Copier un disque fragile, vérifier sa santé, réparer des fichiers.",
            )
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        cw = QWidget()
        lay = QVBoxLayout(cw)
        lay.setContentsMargins(PAGE_MARGIN, 4, PAGE_MARGIN, 24)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        for title_t, desc, badge_text, available, detail, action_id in _TOOLS:
            effective_available = available
            if action_id == "launch_smart":
                effective_available = effective_available and is_module_enabled("disk-health")
            if not effective_available:
                continue
            action = getattr(self, f"_{action_id}", None) if action_id else None
            button_text = "Analyser" if action_id == "launch_smart" else "Ouvrir"
            lay.addWidget(
                _ToolCard(
                    title_t, desc, badge_text, effective_available, action, detail,
                    button_text=button_text,
                    icon=_TOOL_ICONS.get(action_id or "", "tools"),
                )
            )

        lay.addStretch()
        scroll.setWidget(cw)
        root.addWidget(scroll, stretch=1)

    # ── Lancement du rapport S.M.A.R.T. ─────────────────────────────────────

    def _launch_smart(self):
        if self._smart_worker and self._smart_worker.isRunning():
            return

        self._smart_worker = _SmartWorker()
        self._smart_worker.result.connect(self._on_smart_result)
        self._smart_worker.error.connect(self._on_smart_error)
        start_and_keep(self._smart_worker)

    def _on_smart_result(self, disks: list[dict]):
        if not disks:
            QMessageBox.warning(
                self,
                "S.M.A.R.T.",
                "Aucun disque n'a répondu.\n"
                + (
                    "Assurez-vous de lancer Lumina en tant qu'administrateur."
                    if sys.platform == "win32" or shutil.which("smartctl")
                    else "Ce rapport a besoin du programme « smartmontools », à installer sur "
                    "votre ordinateur."
                ),
            )
            return
        dlg = _SmartDialog(disks, self)
        dlg.exec()

    def _on_smart_error(self, msg: str):
        QMessageBox.critical(
            self,
            "Erreur S.M.A.R.T.",
            f"Impossible de lire les données disque :\n{msg}",
        )

    # ── Image disque ──────────────────────────────────────────────────────────

    def _launch_imaging(self):
        from app.ui.imaging_dialog import ImagingDialog

        dlg = ImagingDialog(self)
        dlg.exec()
        if dlg.scan_request:
            self.scan_image_requested.emit(dlg.scan_request)

    # ── Reparation de fichiers ─────────────────────────────────────────────

    def _launch_repair(self):
        from app.ui.repair_dialog import RepairDialog

        dlg = RepairDialog(self)
        dlg.exec()

    # ── Purge des logs ────────────────────────────────────────────────────────

    def _purge_logs(self):
        history_path = _LOGS_DIR / "history.json"
        log_path = _LOGS_DIR / "lumina.log"
        scan_files = list(_LOGS_DIR.glob("scan_*.json"))

        reply = QMessageBox.question(
            self,
            "Effacer les logs",
            f"Cette action supprimera :\n"
            f"  - lumina.log\n"
            f"  - history.json (réinitialisé à [])\n"
            f"  - {len(scan_files)} rapport(s) scan_*.json\n\n"
            "Cette opération est irréversible. Continuer ?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        errors: list[str] = []

        try:
            if log_path.exists():
                log_path.write_text("", encoding="utf-8")
        except OSError as e:
            errors.append(f"lumina.log : {e}")

        try:
            history_path.write_text("[]", encoding="utf-8")
        except OSError as e:
            errors.append(f"history.json : {e}")

        deleted = 0
        for f in scan_files:
            try:
                f.unlink()
                deleted += 1
            except OSError as e:
                errors.append(f"{f.name} : {e}")

        _log.info("Purge des logs effectuee — %d scan_*.json supprime(s).", deleted)

        if errors:
            QMessageBox.warning(
                self,
                "Purge partielle",
                "Certains fichiers n'ont pas pu être supprimés :\n\n" + "\n".join(errors),
            )
        else:
            QMessageBox.information(
                self,
                "Logs effacés",
                f"Logs purgés avec succès.\n"
                f"  - lumina.log vide\n"
                f"  - history.json réinitialisé\n"
                f"  - {deleted} rapport(s) scan supprimé(s)",
            )
