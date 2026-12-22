"""
Lumina — Diagnostic disque.
Informations sur un volume, lancement de CHKDSK, SFC et DISM depuis l'interface.
"""

import subprocess

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.platform import PLATFORM, fsck_command
from app.ui.disk_refresh import DiskListWorker
from app.ui.palette import ERR, LINE, OK, SUB, SURFACE2, TEXT, WARN
from app.ui.widgets import PAGE_MARGIN, Card, PageHeader, icon_tile, muted, section_title

# ═══════════════════════════════════════════════════════════════════════════════
#  Worker subprocess (QThread)
# ═══════════════════════════════════════════════════════════════════════════════

class _CmdWorker(QThread):
    output  = pyqtSignal(str)
    done    = pyqtSignal(int)

    def __init__(self, cmd: list[str], parent=None):
        super().__init__(parent)
        self._cmd = cmd

    def run(self):
        try:
            proc = subprocess.Popen(
                self._cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="cp850" if PLATFORM == "win32" else "utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for line in proc.stdout:
                self.output.emit(line.rstrip())
            proc.wait()
            self.done.emit(proc.returncode)
        except Exception as exc:
            self.output.emit(f"[Erreur] {exc}")
            self.done.emit(-1)


# ═══════════════════════════════════════════════════════════════════════════════
#  Carte de stat disque
# ═══════════════════════════════════════════════════════════════════════════════

class _StatCard(Card):
    def __init__(self, label: str, value: str, color: str = TEXT, parent=None):
        super().__init__(parent, name="StatCard")
        self.setMinimumWidth(150)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(4)
        lay.addWidget(muted(label))
        val_w = QLabel(value)
        val_w.setStyleSheet(f"color: {color}; font-size: 18px; font-weight: 600;")
        lay.addWidget(val_w)


class _ToolBox(Card):
    """Une carte par outil Windows : icône, titre, explication, option et bouton."""

    def __init__(self, icon: str, title: str, desc: str, combo: QComboBox | None,
                 button: QPushButton, parent=None):
        super().__init__(parent, name="RepairTool")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(icon_tile(icon, 36))
        t = QLabel(title)
        t.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 600;")
        head.addWidget(t, stretch=1)
        lay.addLayout(head)
        d = QLabel(desc)
        d.setWordWrap(True)
        d.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        lay.addWidget(d)
        lay.addStretch()
        if combo is not None:
            lay.addWidget(combo)
        lay.addWidget(button)


# ═══════════════════════════════════════════════════════════════════════════════
#  Ecran de diagnostic
# ═══════════════════════════════════════════════════════════════════════════════

class RepairScreen(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker: _CmdWorker | None = None
        self._disk_worker: DiskListWorker | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(PageHeader(
            "Diagnostic",
            "Vérifiez l'état d'un volume et lancez les outils de réparation de Windows."
            if PLATFORM == "win32"
            else "Vérifiez l'état d'un volume avec l'outil de votre système.",
        ))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        cw = QWidget()
        lay = QVBoxLayout(cw)
        lay.setContentsMargins(PAGE_MARGIN, 4, PAGE_MARGIN, PAGE_MARGIN)
        lay.setSpacing(12)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        # ── Selecteur de disque ───────────────────────────────────────────────
        lay.addWidget(section_title("Volume"))
        sel_card = Card(name="RepairPick")
        sel_row = QHBoxLayout(sel_card)
        sel_row.setContentsMargins(16, 12, 16, 12)
        sel_row.setSpacing(10)
        sel_row.addWidget(icon_tile("disk", 36))
        self._disk_combo = QComboBox()
        self._disk_combo.setMinimumWidth(340)
        self._disks: list[dict] = []
        self._load_disks()
        sel_row.addWidget(self._disk_combo, stretch=1)
        analyze_btn = QPushButton("Afficher les informations")
        analyze_btn.setProperty("primary", True)
        analyze_btn.clicked.connect(self._analyze)
        sel_row.addWidget(analyze_btn)
        lay.addWidget(sel_card)

        # ── Stats ─────────────────────────────────────────────────────────────
        self._stats_container = QWidget()
        self._stats_lay = QHBoxLayout(self._stats_container)
        self._stats_lay.setContentsMargins(0, 0, 0, 0)
        self._stats_lay.setSpacing(12)
        self._stats_lay.addStretch()
        lay.addWidget(self._stats_container)

        # ── Outils de reparation ─────────────────────────────────────────────
        lay.addSpacing(6)
        lay.addWidget(section_title(
            "Outils de réparation de Windows" if PLATFORM == "win32" else "Vérification du volume"
        ))

        self._chkdsk_btn = QPushButton(
            "Lancer CHKDSK" if PLATFORM == "win32" else "Vérifier ce volume"
        )
        self._chkdsk_btn.clicked.connect(self._run_chkdsk)

        self._sfc_btn = QPushButton("Lancer SFC")
        self._sfc_btn.clicked.connect(self._run_sfc)
        self._sfc_combo = QComboBox()
        self._sfc_combo.addItem("Réparer (/scannow)", "scannow")
        self._sfc_combo.addItem("Vérifier seulement (/verifyonly)", "verifyonly")
        self._sfc_combo.setToolTip(
            "/scannow : répare les fichiers corrompus\n"
            "/verifyonly : vérifie sans rien modifier"
        )

        self._dism_btn = QPushButton("Lancer DISM")
        self._dism_btn.clicked.connect(self._run_dism)
        self._dism_combo = QComboBox()
        self._dism_combo.addItem("Vérification (/CheckHealth)", "CheckHealth")
        self._dism_combo.addItem("Réparation (/RestoreHealth)", "RestoreHealth")
        self._dism_combo.setToolTip(
            "/CheckHealth : vérification rapide, hors ligne\n"
            "/RestoreHealth : répare via Windows Update (connexion internet requise)"
        )

        tools = QGridLayout()
        tools.setSpacing(12)
        tools.addWidget(_ToolBox(
            "search",
            "CHKDSK" if PLATFORM == "win32" else "Système de fichiers",
            "Vérifie le système de fichiers du volume choisi, sans rien modifier"
            + (" (/scan)." if PLATFORM == "win32" else "."),
            None, self._chkdsk_btn,
        ), 0, 0)
        if PLATFORM == "win32":
            tools.addWidget(_ToolBox(
                "shield", "SFC",
                "Contrôle les fichiers système de Windows et remplace ceux qui sont abîmés.",
                self._sfc_combo, self._sfc_btn,
            ), 0, 1)
            tools.addWidget(_ToolBox(
                "tools", "DISM",
                "Vérifie ou répare l'image de Windows dont SFC se sert.",
                self._dism_combo, self._dism_btn,
            ), 0, 2)
        for c in range(3):
            tools.setColumnStretch(c, 1)
        lay.addLayout(tools)

        # ── Console de sortie ─────────────────────────────────────────────────
        lay.addSpacing(6)
        lay.addWidget(section_title("Résultat"))
        self._console = QTextEdit()
        self._console.setReadOnly(True)
        self._console.setMinimumHeight(220)
        self._console.setStyleSheet(
            "QTextEdit {"
            f"  background-color: {SURFACE2}; color: {TEXT};"
            f"  border: 1px solid {LINE}; border-radius: 8px; padding: 8px;"
            "  font-family: 'Cascadia Mono', 'Consolas', 'Menlo', 'DejaVu Sans Mono', monospace;"
            "  font-size: 12px;"
            "}"
        )
        self._console.setPlaceholderText(
            "Choisissez un volume, puis lancez un outil : le résultat s'affichera ici."
        )
        lay.addWidget(self._console)

        lay.addStretch()
        scroll.setWidget(cw)
        root.addWidget(scroll, stretch=1)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _load_disks(self):
        if self._disk_worker:  # cleared once its last signal is handled
            return
        self._disks = []
        self._disk_combo.clear()
        self._disk_combo.addItem("Recherche des disques...")

        self._disk_worker = DiskListWorker(self)
        self._disk_worker.loaded.connect(self._on_disks_loaded)
        self._disk_worker.finished.connect(self._on_disk_worker_finished)
        self._disk_worker.start()

    def _on_disk_worker_finished(self):
        if self._disk_worker:
            self._disk_worker.deleteLater()
            self._disk_worker = None

    def _on_disks_loaded(self, disks: list, error: str):
        self._disks = disks
        self._disk_combo.clear()
        if error:
            self._disk_combo.addItem("Aucun disque detecte")
            return
        if not self._disks:
            self._disk_combo.addItem("Aucun disque detecte")
            return
        for d in self._disks:
            self._disk_combo.addItem(
                f"{d.get('name','?')}  ({d.get('device','')})",
            )

    def _current_disk(self) -> dict | None:
        idx = self._disk_combo.currentIndex()
        if 0 <= idx < len(self._disks):
            return self._disks[idx]
        return None

    def _analyze(self):
        disk = self._current_disk()
        if not disk:
            return

        device  = disk.get("device", "?")
        total   = disk.get("size_gb", 0.0)
        used    = disk.get("used_gb", 0.0)
        free    = max(0.0, total - used)
        fstype  = disk.get("model", "Inconnu")

        pct = (used / total * 100) if total > 0 else 0
        pct_col = ERR if pct > 90 else (WARN if pct > 75 else OK)

        while self._stats_lay.count() > 1:
            item = self._stats_lay.takeAt(0)
            if w := item.widget():
                w.hide()
                w.deleteLater()

        data = [
            ("Volume",        device,             TEXT),
            ("Espace total",  f"{total:.1f} Go",  TEXT),
            ("Espace libre",  f"{free:.1f} Go",   OK),
            ("Utilisation",   f"{pct:.0f}%",      pct_col),
        ]
        for i, (label, value, color) in enumerate(data):
            sc = _StatCard(label, value, color)
            self._stats_lay.insertWidget(i, sc)

        self._console.setPlainText(
            f"Disque analyse : {disk.get('name','?')}\n"
            f"Peripherique   : {device}\n"
            f"Taille totale  : {total:.1f} Go\n"
            f"Espace utilise : {used:.1f} Go ({pct:.0f}%)\n"
            f"Espace libre   : {free:.1f} Go\n"
            f"Modele/FS      : {fstype}\n\n"
            "Selectionnez un outil ci-dessous pour lancer une analyse approfondie."
        )

    def _run_chkdsk(self):
        disk = self._current_disk()
        if not disk:
            return
        if PLATFORM != "win32":
            self._run_cmd(fsck_command(str(disk.get("device", ""))))
            return
        drive = disk.get("device", "C:").strip().rstrip("\\")
        if not drive.endswith(":"):
            drive = "C:"
        self._run_cmd(["chkdsk", drive, "/scan"])

    def _run_sfc(self):
        mode = self._sfc_combo.currentData() or "scannow"
        self._run_cmd(["sfc", f"/{mode}"])

    def _run_dism(self):
        op = self._dism_combo.currentData() or "CheckHealth"
        if op == "RestoreHealth":
            reply = QMessageBox.warning(
                self,
                "DISM RestoreHealth",
                "Cette operation peut prendre plusieurs minutes\n"
                "et necessite une connexion internet active.\n\n"
                "Continuer ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._run_cmd(["dism", "/Online", "/Cleanup-Image", f"/{op}"])

    def _run_cmd(self, cmd: list[str]):
        if self._worker and self._worker.isRunning():
            return

        self._console.setPlainText(f"Execution : {' '.join(cmd)}\n{'-'*60}\n")

        self._worker = _CmdWorker(cmd)
        self._worker.output.connect(lambda line: self._console.append(line))
        self._worker.done.connect(self._on_cmd_done)
        self._worker.start()

    def _on_cmd_done(self, code: int):
        msg = f"\n{'-'*60}\nTermine (code {code})"
        if code == 0:
            msg += " — Aucune erreur detectee."
        elif PLATFORM != "win32":
            # fsck -n: 4 means problems left as they are.
            msg += (
                " — Des problèmes ont été trouvés. Rien n'a été modifié."
                if code in (1, 4)
                else " — La vérification n'a pas pu se faire."
            )
        elif code == 1:
            msg += " — Erreurs corrigees."
        elif code == 2:
            msg += " — Des problemes ont ete detectes mais non corriges."
        else:
            msg += " — Erreur ou acces refuse."
        self._console.append(msg)
