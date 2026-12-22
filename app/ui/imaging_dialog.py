"""
Lumina — ImagingDialog.

Copies a whole disk to an image file with :class:`app.core.imaging.DiskImager`
(ddrescue-style, resumable), shows a live sector map, and offers to scan the
image once it is done. Scanning the image instead of the disk means an old or
failing disk is read only once.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from PyQt6.QtCore import QRectF, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.core import mount_guard
from app.core.disk_detector import DiskDetector, call_with_timeout
from app.core.imaging import (
    BAD,
    FINISHED,
    NON_TRIED,
    NON_TRIMMED,
    DeviceStalledError,
    DiskImager,
    ImagingError,
    ImagingProgress,
    ImagingResult,
    check_destination,
    default_map_path,
)
from app.core.platform import device_size, to_raw_device
from app.core.recovery import default_recovery_dir, ensure_lumina_log
from app.ui.palette import (
    ERR,
    LED_ERR,
    LED_OK,
    LED_WARN,
    LINE,
    MUTED,
    OK,
    SUB,
    SURFACE2,
    TEXT,
    TRACK,
    WARN,
    WARN_BG,
    WARN_LINE,
)
from app.ui.titanium import ToggleSwitch, mono_font
from app.ui.widgets import Card, icon_tile

_log = logging.getLogger("lumina.imaging")

_STATUS_COLORS = {
    FINISHED: QColor(LED_OK),
    BAD: QColor(LED_ERR),
    NON_TRIMMED: QColor(LED_WARN),
    NON_TRIED: QColor(TRACK),
}

_PHASE_LABELS = {
    "files_scan": "0/4 — Recherche des photos et vidéos sur le disque",
    "files": "0/4 — Copie des photos et vidéos en premier",
    "copy": "1/4 — Copie rapide",
    "fill": "2/4 — Zones sautées",
    "split": "3/4 — Secteur par secteur",
    "retry": "4/4 — Nouvelles tentatives",
}


def _fmt_bytes(n: float) -> str:
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if abs(n) < 1024 or unit == "To":
            return f"{int(n)} o" if unit == "o" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} To"


def _fmt_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min {s:02d} s"


# ─────────────────────────────────────────────────────────────────────────────
#  Workers
# ─────────────────────────────────────────────────────────────────────────────


class _ListWorker(QThread):
    """Lists disks off the UI thread (PowerShell can take a few seconds)."""

    done = pyqtSignal(list, list)

    def run(self) -> None:
        # Volumes first: a volume that does not answer is then known, and the
        # letter mapping of the physical listing skips it instead of waiting.
        try:
            logical = DiskDetector.list_disks()
        except Exception:
            logical = []
        try:
            physical = DiskDetector.list_physical_disks()
        except Exception:
            physical = []
        self.done.emit(physical, logical)


class _ProtectWorker(QThread):
    """Runs mountvol off the UI thread (it waits up to 20 s per call)."""

    done = pyqtSignal(bool, list)

    def __init__(self, letters: list[str]) -> None:
        super().__init__()
        self._letters = letters

    def run(self) -> None:
        try:
            off, failed = mount_guard.protect(self._letters)
        except Exception:
            off, failed = False, list(self._letters)
        self.done.emit(off, failed)


class _ImagingWorker(QThread):
    progress = pyqtSignal(object, list)  # ImagingProgress, map ranges
    finished_ok = pyqtSignal(object)  # ImagingResult
    stalled = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, imager: DiskImager) -> None:
        super().__init__()
        self._imager = imager
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        def on_progress(p: ImagingProgress) -> None:
            ranges = self._imager.map.ranges() if self._imager.map else []
            self.progress.emit(p, ranges)

        try:
            result = self._imager.run(progress_cb=on_progress, stop_flag=self._stop.is_set)
            if self._imager.map is not None:
                self.progress.emit(self._imager.snapshot(), self._imager.map.ranges())
            self.finished_ok.emit(result)
        except DeviceStalledError as exc:
            self.stalled.emit(str(exc))
        except (ImagingError, OSError) as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # pragma: no cover - defensive
            _log.exception("Imaging failed")
            self.failed.emit(str(exc))


# ─────────────────────────────────────────────────────────────────────────────
#  Sector map widget
# ─────────────────────────────────────────────────────────────────────────────


class _MapBar(QWidget):
    """Horizontal map of the disk: green = saved, red = bad, amber = to split."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(18)
        self._size = 0
        self._ranges: list[tuple[int, int, str]] = []

    def set_ranges(self, size: int, ranges: list[tuple[int, int, str]]) -> None:
        self._size = size
        self._ranges = ranges
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(rect, 5, 5)
        p.setClipPath(clip)
        p.fillRect(rect, _STATUS_COLORS[NON_TRIED])
        if self._size > 0:
            width = rect.width()
            for start, end, status in self._ranges:
                if status == NON_TRIED:
                    continue
                x0 = rect.left() + width * start / self._size
                w = max(1.0, width * (end - start) / self._size)
                p.fillRect(QRectF(x0, rect.top(), w, rect.height()), _STATUS_COLORS[status])
        p.end()


# ─────────────────────────────────────────────────────────────────────────────
#  Dialog
# ─────────────────────────────────────────────────────────────────────────────


class ImagingDialog(QDialog):
    """Pick a disk → copy it to an image → scan the image."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        ensure_lumina_log()
        self.setWindowTitle("Lumina — Créer une image disque")
        self.setMinimumSize(700, 600)

        self.scan_request: dict | None = None
        self._disks: list[dict] = []
        self._worker: _ImagingWorker | None = None
        self._list_worker: _ListWorker | None = None
        self._close_when_stopped = False
        self._last_result: ImagingResult | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(icon_tile("image", 44), alignment=Qt.AlignmentFlag.AlignTop)
        head_col = QVBoxLayout()
        head_col.setSpacing(4)
        title = QLabel("Créer une image disque")
        title.setStyleSheet(f"color: {TEXT}; font-size: 18px; font-weight: 600;")
        head_col.addWidget(title)
        intro = QLabel(
            "Recommandé pour un disque ancien ou qui fait du bruit : Lumina lit le disque "
            "une seule fois et enregistre une copie complète (image). Toutes les analyses "
            "se font ensuite sur cette copie, sans fatiguer le disque. Les secteurs "
            "illisibles sont sautés puis retentés un par un à la fin. Vous pouvez arrêter "
            "à tout moment et reprendre plus tard."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        head_col.addWidget(intro)
        head.addLayout(head_col, 1)
        root.addLayout(head)

        # ── Settings ──────────────────────────────────────────────────────
        settings = Card(name="ImagingSettings")
        form = QFormLayout(settings)
        form.setContentsMargins(18, 16, 18, 16)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        self._src_combo = QComboBox()
        self._src_combo.setMinimumWidth(360)
        self._src_combo.currentIndexChanged.connect(self._on_source_changed)
        src_row.addWidget(self._src_combo, 1)
        self._refresh_btn = QPushButton("Actualiser")
        self._refresh_btn.setAutoDefault(False)
        self._refresh_btn.clicked.connect(self._refresh_disks)
        src_row.addWidget(self._refresh_btn)
        form.addRow(self._form_label("Disque à copier"), src_row)

        dst_row = QHBoxLayout()
        dst_row.setSpacing(8)
        self._dst_edit = QLineEdit()
        self._dst_edit.setPlaceholderText("Fichier image à créer (.img) sur un AUTRE disque")
        dst_row.addWidget(self._dst_edit, 1)
        self._browse_btn = QPushButton("Parcourir…")
        self._browse_btn.setAutoDefault(False)
        self._browse_btn.clicked.connect(self._on_browse)
        dst_row.addWidget(self._browse_btn)
        form.addRow(self._form_label("Enregistrer l'image"), dst_row)

        self._retries = QSpinBox()
        self._retries.setRange(0, 5)
        self._retries.setValue(1)
        self._retries.setFixedWidth(90)
        self._retries.setToolTip("Nombre de nouvelles lectures des secteurs illisibles à la fin.")
        form.addRow(self._form_label("Relectures des zones illisibles"), self._retries)

        self._media_first = ToggleSwitch("Copier d'abord les photos et les vidéos (recommandé)")
        self._media_first.setChecked(True)
        self._media_first.setToolTip(
            "Lumina lit la liste des fichiers du disque, copie les photos et les vidéos, "
            "puis les documents, et seulement ensuite le reste du disque. "
            "Si le disque lâche en cours de route, l'essentiel est déjà sauvé."
        )
        form.addRow("", self._media_first)

        self._src_info = QLabel("")
        self._src_info.setWordWrap(True)
        self._src_info.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        form.addRow("", self._src_info)
        root.addWidget(settings)

        # ── Protection (Windows) ──────────────────────────────────────────
        self._protected = False
        self._protect_worker: _ProtectWorker | None = None
        self._protect_box = QWidget()
        self._protect_box.setObjectName("ProtectBox")
        self._protect_box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._protect_box.setStyleSheet(
            f"QWidget#ProtectBox {{ background-color: {WARN_BG}; border: 1px solid {WARN_LINE};"
            f" border-left: 4px solid {LED_WARN}; border-radius: 4px; }}"
        )
        prot_row = QHBoxLayout(self._protect_box)
        prot_row.setContentsMargins(14, 10, 12, 10)
        prot_row.setSpacing(12)
        prot_row.addWidget(icon_tile("shield", 32, WARN))
        self._protect_lbl = QLabel(
            "Vieux disque ? Empêchez Windows de l'ouvrir pendant la copie : "
            "il ne sera plus bloqué ni fatigué par l'Explorateur."
        )
        self._protect_lbl.setWordWrap(True)
        self._protect_lbl.setStyleSheet(f"color: {TEXT}; font-size: 12px;")
        prot_row.addWidget(self._protect_lbl, 1)
        self._protect_btn = QPushButton("Protéger le disque")
        self._protect_btn.setAutoDefault(False)
        self._protect_btn.clicked.connect(self._on_protect)
        prot_row.addWidget(self._protect_btn)
        self._protect_box.setVisible(mount_guard.supported())
        root.addWidget(self._protect_box)

        # ── Progress ──────────────────────────────────────────────────────
        prog_card = Card(name="ImagingProgress")
        prog = QVBoxLayout(prog_card)
        prog.setContentsMargins(18, 14, 18, 16)
        prog.setSpacing(10)
        self._phase_lbl = QLabel("En attente.")
        self._phase_lbl.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 600;")
        prog.addWidget(self._phase_lbl)

        self._progress = QProgressBar()
        self._progress.setRange(0, 1000)
        self._progress.setTextVisible(False)
        self._progress.setFormat("0,0 %")
        prog.addWidget(self._progress)

        map_title = QLabel("Carte du disque")
        map_title.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        prog.addWidget(map_title)
        self._map_bar = _MapBar()
        prog.addWidget(self._map_bar)

        legend = QLabel(
            f"<span style='color:{LED_OK}'>■</span>&nbsp;sauvegardé &nbsp;&nbsp; "
            f"<span style='color:{LED_WARN}'>■</span>&nbsp;à relire secteur par secteur &nbsp;&nbsp; "
            f"<span style='color:{LED_ERR}'>■</span>&nbsp;illisible &nbsp;&nbsp; "
            f"<span style='color:{TRACK}'>■</span>&nbsp;pas encore lu"
        )
        legend.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        prog.addWidget(legend)

        self._stats = QLabel("")
        self._stats.setFont(mono_font(12))
        self._stats.setStyleSheet(
            f"background-color: {SURFACE2}; border: 1px solid {LINE}; border-radius: 3px;"
            f"padding: 8px 10px; color: {TEXT}; font-size: 12px;"
        )
        self._stats.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._stats.setVisible(False)
        prog.addWidget(self._stats)
        root.addWidget(prog_card)
        root.addStretch(1)

        # ── Buttons ───────────────────────────────────────────────────────
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self._start_btn = QPushButton("Démarrer la copie")
        self._start_btn.setProperty("primary", True)
        self._start_btn.clicked.connect(self._on_start)
        self._stop_btn = QPushButton("Arrêter")
        self._stop_btn.setEnabled(False)
        self._stop_btn.setAutoDefault(False)
        self._stop_btn.clicked.connect(self._on_stop)
        self._scan_btn = QPushButton("Analyser cette image")
        self._scan_btn.setProperty("primary", True)
        self._scan_btn.setEnabled(False)
        self._scan_btn.setAutoDefault(False)
        self._scan_btn.clicked.connect(self._on_scan_image)
        # An image copied earlier (another day, another Lumina) can be
        # analysed as soon as it is chosen, without copying anything.
        self._dst_edit.textChanged.connect(self._refresh_scan_btn)
        self._close_btn = QPushButton("Fermer")
        self._close_btn.setAutoDefault(False)
        self._close_btn.clicked.connect(self.close)
        btns.addWidget(self._start_btn)
        btns.addWidget(self._stop_btn)
        btns.addStretch(1)
        btns.addWidget(self._scan_btn)
        btns.addWidget(self._close_btn)
        root.addLayout(btns)

        self._refresh_disks()

    @staticmethod
    def _form_label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        return lbl

    # ── Disk list ─────────────────────────────────────────────────────────

    def _refresh_disks(self) -> None:
        if self._list_worker is not None and self._list_worker.isRunning():
            return
        self._src_combo.clear()
        self._src_combo.addItem("Recherche des disques… (jusqu'à une minute)", None)
        self._src_combo.setEnabled(False)
        self._refresh_btn.setEnabled(False)
        self._list_worker = _ListWorker()
        self._list_worker.done.connect(self._on_disks_listed)
        self._list_worker.start()

    def _on_disks_listed(self, physical: list, logical: list) -> None:
        self._disks = list(physical) + list(logical)
        self._src_combo.clear()
        for d in self._disks:
            self._src_combo.addItem(self._disk_label(d), d)
        if not self._disks:
            self._src_combo.addItem("Aucun disque détecté — lancez Lumina en administrateur", None)
        self._src_combo.setEnabled(bool(self._disks))
        self._refresh_btn.setEnabled(True)
        # Pre-select the first external physical disk: the usual rescue case.
        for i, d in enumerate(self._disks):
            if d.get("kind") == "physical" and d.get("interface") == "USB":
                self._src_combo.setCurrentIndex(i)
                break
        self._on_source_changed()
        stuck = self._stuck_letters()
        if stuck and not self._protected:
            self._protect_lbl.setText(
                f"⚠ Windows n'arrive pas à lire {', '.join(stuck)} : il bloque sur ce disque. "
                "Cliquez sur « Protéger le disque » avant de démarrer la copie."
            )
            self._protect_lbl.setStyleSheet(f"font-size: 12px; color: {ERR}; font-weight: 600;")

    @staticmethod
    def _disk_label(d: dict) -> str:
        size = f"{d.get('size_gb', 0):.1f} Go"
        if d.get("kind") == "physical":
            letters = ", ".join(d.get("letters") or []) or (
                "aucune lettre" if d.get("letters_known", True) else "lettre inconnue")
            label = f"{d.get('name')} · {size} · {d.get('interface')} · {letters}"
            if d.get("is_system"):
                label += " · DISQUE SYSTÈME"
            return label
        if d.get("responding") is False:
            return f"Volume {d.get('device')} · ne répond pas (préférez le disque physique)"
        return f"Volume {d.get('device')} · {size} · {d.get('model', '')}"

    def _stuck_letters(self) -> list[str]:
        return [d["device"] for d in self._disks
                if d.get("kind") == "logical" and d.get("responding") is False]

    def _letters_to_hide(self) -> list[str]:
        letters = list(self._stuck_letters())
        d = self._current_disk()
        if d and d.get("kind") == "physical" and not d.get("is_system"):
            letters += [x for x in d.get("letters") or [] if x not in letters]
        return letters

    def _on_protect(self) -> None:
        letters = self._letters_to_hide()
        what = (f"retirer la lettre {', '.join(letters)} du vieux disque (rien n'est écrit "
                "sur le disque, seul Windows oublie la lettre) ;\n• " if letters else "")
        ans = QMessageBox.question(
            self, "Protéger le disque",
            "Windows essaie sans arrêt d'ouvrir le vieux disque, ce qui le bloque et le "
            "fatigue. Lumina va :\n\n• " + what +
            "empêcher Windows d'ouvrir tout seul les disques que vous branchez, le temps "
            "de la copie.\n\nTout redevient normal quand vous fermez cette fenêtre.\n\n"
            "Continuer ?",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._protect_btn.setEnabled(False)
        self._protect_lbl.setText("Protection en cours…")
        self._protect_worker = _ProtectWorker(letters)
        self._protect_worker.done.connect(self._on_protected)
        self._protect_worker.start()

    def _on_protected(self, off: bool, failed: list) -> None:
        self._protect_btn.setEnabled(True)
        if not off:
            self._protect_lbl.setText(
                "La protection n'a pas pu être activée. Vous pouvez quand même lancer la copie."
            )
            self._protect_lbl.setStyleSheet(f"font-size: 12px; color: {ERR};")
            return
        self._protected = True
        self._protect_btn.setEnabled(False)
        self._protect_btn.setText("Disque protégé")
        self._protect_lbl.setText(
            "🛡 Protection active : Windows n'ouvre plus le vieux disque. "
            "Elle sera retirée à la fermeture de cette fenêtre."
        )
        self._protect_lbl.setStyleSheet(f"font-size: 12px; color: {OK}; font-weight: 600;")
        note = ""
        if failed:
            note = (f"\n\n(La lettre {', '.join(failed)} n'a pas pu être retirée : "
                    "le débranchement suffit en général.)")
        QMessageBox.information(
            self, "Débranchez puis rebranchez le disque",
            "Dernière étape :\n\n"
            "1. Débranchez le câble USB du vieux disque.\n"
            "2. Attendez 10 secondes.\n"
            "3. Rebranchez-le.\n"
            "4. Attendez 30 secondes que le disque tourne.\n\n"
            "Cliquez ensuite sur OK : Lumina recherchera le disque." + note,
        )
        self._refresh_disks()

    def _restore_windows(self) -> None:
        if self._protected:
            mount_guard.restore()
            self._protected = False

    def _current_disk(self) -> dict | None:
        data = self._src_combo.currentData()
        return data if isinstance(data, dict) else None

    def _on_source_changed(self) -> None:
        d = self._current_disk()
        if d is None:
            self._src_info.setText("")
            return
        if d.get("kind") == "physical":
            info = ("Disque entier : toutes les partitions, la table de partitions et "
                    "l'espace non alloué seront copiés. C'est le meilleur choix pour récupérer "
                    "des fichiers.")
        else:
            info = ("Volume seul : seule cette partition sera copiée. Préférez le disque "
                    "physique entier si la partition est abîmée.")
        if d.get("is_system"):
            info = "⚠ Ce disque contient Windows. " + info
        self._src_info.setText(info)
        if not self._dst_edit.text().strip():
            self._dst_edit.setText(str(self._suggest_path(d)))

    @staticmethod
    def _suggest_path(d: dict) -> Path:
        base = Path(default_recovery_dir() or Path.home())
        model = "".join(c if c.isalnum() else "_" for c in str(d.get("model", "disque")))
        model = "_".join(filter(None, model.split("_")))[:40] or "disque"
        return base / f"image_{model}_{time.strftime('%Y%m%d')}.img"

    def _on_browse(self) -> None:
        start = self._dst_edit.text().strip() or str(Path.home())
        path, _ = QFileDialog.getSaveFileName(
            self, "Enregistrer l'image disque", start, "Image disque (*.img);;Tous (*.*)",
        )
        if path:
            if not path.lower().endswith(".img"):
                path += ".img"
            self._dst_edit.setText(path)

    # ── Imaging ───────────────────────────────────────────────────────────

    def _source_path(self, d: dict) -> str:
        device = str(d.get("device", ""))
        if d.get("kind") == "physical":
            return device
        try:
            return to_raw_device(device)
        except ValueError:
            return device

    def _on_start(self) -> None:
        d = self._current_disk()
        if d is None:
            QMessageBox.warning(self, "Lumina", "Choisissez un disque source.")
            return
        if d.get("responding") is False:
            QMessageBox.warning(
                self, "Lumina",
                f"Windows n'arrive pas à lire le volume {d.get('device')}.\n\n"
                "Choisissez plutôt le disque physique (« Disque physique N — … ») : "
                "il est lu secteur par secteur, sans passer par le système de fichiers.",
            )
            return
        dest = self._dst_edit.text().strip()
        if not dest:
            QMessageBox.warning(self, "Lumina", "Choisissez où enregistrer l'image.")
            return
        dest_path = Path(dest)
        source = self._source_path(d)

        if d.get("is_system"):
            ans = QMessageBox.question(
                self, "Disque système",
                "Ce disque contient Windows. Copier le disque système est possible mais "
                "rarement utile pour récupérer un vieux disque.\n\nContinuer quand même ?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        resume = False
        if default_map_path(dest_path).exists() and dest_path.exists():
            box = QMessageBox(self)
            box.setWindowTitle("Image existante")
            box.setText("Une image partielle existe déjà à cet emplacement.\n\n"
                        "Reprendre là où la copie s'était arrêtée ?")
            resume_btn = box.addButton("Reprendre", QMessageBox.ButtonRole.AcceptRole)
            restart_btn = box.addButton("Recommencer à zéro", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton("Annuler", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is resume_btn:
                resume = True
            elif clicked is not restart_btn:
                return
        elif dest_path.exists():
            ans = QMessageBox.question(
                self, "Fichier existant", f"{dest_path.name} existe déjà. Le remplacer ?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        try:
            done, measured = call_with_timeout(f"size-{source}", lambda: device_size(source), 10.0)
        except Exception:
            done, measured = False, 0
        size = (measured if done else 0) or int(d.get("size_bytes") or 0)
        try:
            check_destination(
                source, dest_path, size,
                source_letters=tuple(d.get("letters") or ()), resume=resume,
            )
        except ImagingError as exc:
            QMessageBox.critical(self, "Destination refusée", str(exc))
            return

        imager = DiskImager(
            source, dest_path,
            sector_size=int(d.get("bytes_per_sector") or 512) if d.get("kind") == "physical" else 512,
            retries=self._retries.value(),
            resume=resume,
            priority_files=self._media_first.isChecked(),
        )
        self._worker = _ImagingWorker(imager)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_finished)
        self._worker.stalled.connect(self._on_stalled)
        self._worker.failed.connect(self._on_failed)
        self._worker.finished.connect(self._on_worker_exit)
        self._image_path = dest_path
        self._source_disk = d
        self._set_running(True)
        self._phase_lbl.setText("Démarrage…")
        _log.info(
            "imaging_ui_start source=%s image=%s resume=%s media_first=%s",
            source, dest_path, resume, self._media_first.isChecked(),
        )
        self._worker.start()

    def _set_running(self, running: bool) -> None:
        self._start_btn.setEnabled(not running)
        self._stop_btn.setEnabled(running)
        for w in (self._src_combo, self._refresh_btn, self._dst_edit, self._browse_btn,
                  self._retries, self._media_first):
            w.setEnabled(not running)
        if running:
            self._scan_btn.setEnabled(False)

    def _on_progress(self, p: ImagingProgress, ranges: list) -> None:
        self._phase_lbl.setText(_PHASE_LABELS.get(p.phase, p.phase))
        self._progress.setValue(int(p.percent * 10))
        self._progress.setFormat(f"{p.percent:.1f} %".replace(".", ","))
        self._map_bar.set_ranges(p.size, ranges)
        remaining = p.size - p.rescued - p.bad
        eta = remaining / p.rate_bps if p.rate_bps > 0 and p.phase == "copy" else None
        lines = [
            f"Sauvegardé   : {_fmt_bytes(p.rescued)} / {_fmt_bytes(p.size)}",
            f"Illisible    : {_fmt_bytes(p.bad)}   (erreurs de lecture : {p.read_errors})",
            f"Restant      : {_fmt_bytes(remaining)}",
            f"Vitesse      : {_fmt_bytes(p.rate_bps)}/s",
            f"Temps écoulé : {_fmt_duration(p.elapsed_s)}"
            + (f"   ·   reste ≈ {_fmt_duration(eta)}" if eta else ""),
        ]
        if p.media_files:
            lines.append(
                f"Photos/vidéos: {p.media_files} fichiers, "
                f"{_fmt_bytes(p.media_saved)} / {_fmt_bytes(p.media_bytes)} déjà sauvés"
            )
        self._stats.setText("\n".join(lines))
        self._stats.setVisible(bool(lines))

    def _on_finished(self, result: ImagingResult) -> None:
        self._last_result = result
        if self._close_when_stopped:
            return
        if result.completed:
            pct_bad = 100.0 * result.bad / result.size if result.size else 0.0
            self._phase_lbl.setText("Image terminée.")
            msg = (f"Image terminée en {_fmt_duration(result.elapsed_s)}.\n\n"
                   f"Sauvegardé : {_fmt_bytes(result.rescued)}\n"
                   f"Illisible : {_fmt_bytes(result.bad)} ({pct_bad:.3f} %)\n\n"
                   "Vous pouvez maintenant débrancher le disque et analyser l'image.")
            QMessageBox.information(self, "Image terminée", msg)
        else:
            self._phase_lbl.setText("Arrêté — reprise possible.")
            QMessageBox.information(
                self, "Copie arrêtée",
                "La copie est arrêtée. Relancez-la plus tard avec le même fichier image : "
                "Lumina reprendra où elle s'est arrêtée.\n\n"
                "Vous pouvez aussi analyser dès maintenant la partie déjà copiée.",
            )

    def _on_stalled(self, msg: str) -> None:
        self._phase_lbl.setText("Le disque ne répond plus.")
        QMessageBox.warning(
            self, "Le disque ne répond plus",
            f"{msg}\n\nLa progression est enregistrée.\n\n"
            "1. Fermez Lumina.\n2. Débranchez l'adaptateur USB et l'alimentation du disque, "
            "attendez une minute.\n3. Rebranchez, relancez Lumina et choisissez « Reprendre ».\n\n"
            "Si le disque claque ou ne tourne plus, arrêtez : un laboratoire de récupération "
            "sera nécessaire.",
        )

    def _on_failed(self, msg: str) -> None:
        self._phase_lbl.setText("Erreur.")
        QMessageBox.critical(self, "Erreur pendant la copie", msg)

    def _on_worker_exit(self) -> None:
        self._set_running(False)
        self._stop_btn.setText("Arrêter")
        self._worker = None
        self._refresh_scan_btn()
        if self._close_when_stopped:
            self.accept()

    def _on_stop(self) -> None:
        if self._worker is not None:
            self._worker.stop()
            self._stop_btn.setEnabled(False)
            self._stop_btn.setText("Arrêt en cours…")

    def _chosen_image(self) -> Path | None:
        text = self._dst_edit.text().strip()
        if text and Path(text).is_file():
            return Path(text)
        path = getattr(self, "_image_path", None)
        return Path(path) if path and Path(path).is_file() else None

    def _refresh_scan_btn(self, *_args) -> None:
        running = self._worker is not None and self._worker.isRunning()
        self._scan_btn.setEnabled(not running and self._chosen_image() is not None)

    def _image_incomplete(self, path: Path) -> bool:
        result = self._last_result
        if result is not None and Path(result.image_path) == path:
            return not result.completed
        try:
            payload = json.loads(default_map_path(path).read_text(encoding="utf-8"))
            return any(str(item[2]) in (NON_TRIED, NON_TRIMMED) for item in payload["ranges"])
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return False  # no map: an image made by another tool

    def _on_scan_image(self) -> None:
        path = self._chosen_image()
        if path is None:
            return
        if self._image_incomplete(path):
            ans = QMessageBox.question(
                self, "Image incomplète",
                "L'image n'est pas terminée : seuls les fichiers de la partie déjà copiée "
                "seront trouvés. Analyser quand même ?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        size = path.stat().st_size
        src = getattr(self, "_source_disk", {}) or {}
        self.scan_request = {
            "device": str(path),
            "name": f"Image de {src.get('model', 'disque')} ({path.name})",
            "size_gb": round(size / (1024 ** 3), 1),
            "used_gb": 0.0,
            "size_bytes": size,
            "model": "Image disque",
            "interface": "Image",
            "kind": "image",
        }
        self.accept()

    # ── Close ─────────────────────────────────────────────────────────────

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            ans = QMessageBox.question(
                self, "Copie en cours",
                "Une copie est en cours. L'arrêter ? (Vous pourrez la reprendre plus tard.)",
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._close_when_stopped = True
                self._on_stop()
            event.ignore()
            return
        self._restore_windows()
        event.accept()

    def reject(self) -> None:
        # Esc key: same rules as the close button.
        if self._worker is not None and self._worker.isRunning():
            self.close()
            return
        super().reject()

    def done(self, result: int) -> None:
        # accept() ("Analyser cette image") and reject() both end here.
        self._restore_windows()
        super().done(result)
