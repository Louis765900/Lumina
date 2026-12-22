"""
Lumina — Scan en cours.
Barre de progression, fichiers trouvés en temps réel,
pause / reprise / annulation, temps restant, chronomètre.
"""

import json
import logging
import time
from collections import deque
from pathlib import Path

from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.i18n import t
from app.core.recovery import ensure_lumina_log
from app.core.settings import is_demo_enabled
from app.ui.glyphs import glyph
from app.ui.palette import (
    ACCENT,
    ACCENT_SOFT,
    ACCENT_SOFT2,
    ACCENT_TEXT,
    HOVER,
    LED_WARN,
    LINE,
    LINE2,
    MUTED,
    NEUTRAL_BG,
    OK,
    OK_BG,
    SUB,
    SURFACE,
    TEXT,
    WARN,
    WARN_BG,
)
from app.ui.titanium import Led, RingGauge, SegmentedBar
from app.ui.widgets import PAGE_MARGIN, Card, PageHeader, muted, section_title
from app.workers.scan_worker import ScanWorker

# Categories de types pour le compteur live
_CAT_MAP: dict[str, set[str]] = {
    "Images":    {"JPG","JPEG","PNG","BMP","GIF","TIFF","WEBP","HEIC","HEIF","PSD","SVG",
                  "CR2","CR3","NEF","ARW","DNG","ORF","RW2","RAF","PEF","SRW","AI","EPS","INDD"},
    "Vidéos":    {"MP4","MOV","MKV","AVI","FLV","WMV","MPG","M2TS","3GP","VOB","RM","MXF","MKA"},
    "Audio":     {"MP3","WAV","FLAC","AAC","OGG","WMA","M4A","AIFF","OPUS","APE","WV"},
    "Documents": {"PDF","DOC","DOCX","XLS","XLSX","PPT","PPTX","ODT","ODS","TXT",
                  "HTML","XML","RTF","EML","PST","VCF","ICS","DWG","WMF"},
    "Archives":  {"ZIP","RAR","7Z","GZ","BZ2","XZ","TAR","ISO","EPUB","CAB","SWF"},
}

# Icone de chaque categorie
_CAT_GLYPH: dict[str, str] = {
    "Images": "image", "Vidéos": "video", "Audio": "audio",
    "Documents": "report", "Archives": "archive", "Autres": "file",
}


def _category_of(ext: str) -> str:
    for cat, types in _CAT_MAP.items():
        if ext in types:
            return cat
    return "Autres"


# ═══════════════════════════════════════════════════════════════════════════════
#  Barre de progression
# ═══════════════════════════════════════════════════════════════════════════════

class _ProgressBar(SegmentedBar):
    """Row of lamps lit with the real progress; amber while the scan is paused."""

    def __init__(self, parent=None):
        super().__init__(0.0, ACCENT, 10, parent)
        self._value = 0
        self.setAccessibleName("Progression de l'analyse")

    def set_value(self, v: int):
        self._value = max(0, min(100, v))
        self.set_fraction(self._value / 100)

    def set_paused(self, v: bool):
        self.set_color(LED_WARN if v else ACCENT)


# ═══════════════════════════════════════════════════════════════════════════════
#  Ecran de scan
# ═══════════════════════════════════════════════════════════════════════════════

ensure_lumina_log()
_log = logging.getLogger("lumina.recovery")


class ScanScreen(QWidget):
    scan_finished  = pyqtSignal(list)
    scan_cancelled = pyqtSignal()
    paused_changed = pyqtSignal(bool)
    _MAX_LOG_ROWS = 800

    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker: ScanWorker | None = None
        self._disk: dict = {}
        self._found_count  = 0
        self._bad_sectors  = 0
        self._start_time   = 0.0
        self._had_error    = False
        self._speed_buf: deque = deque()
        self._cat_counts: dict[str, int] = {
            "Images": 0, "Vidéos": 0, "Audio": 0,
            "Documents": 0, "Archives": 0, "Autres": 0,
        }

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._update_elapsed)

        # Found files are shown a few times a second, not batch by batch: at
        # the end of a scan thousands of batches arrive at once, and building
        # table rows for each of them froze the window for minutes.
        self._pending_rows: deque = deque(maxlen=self._MAX_LOG_ROWS)
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(200)
        self._flush_timer.timeout.connect(self._flush_found)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── En-tete ────────────────────────────────────────────────────────────
        header = PageHeader("Analyse en cours…", " ")
        self._title = header.title
        self._disk_lbl = header.subtitle
        self._pause_btn = QPushButton("Pause")
        self._pause_btn.setIcon(QIcon(glyph("pause", TEXT, 16)))
        self._pause_btn.setMinimumWidth(110)
        self._pause_btn.clicked.connect(self._on_pause)
        header.add_action(self._pause_btn)
        self._cancel_btn = QPushButton("Annuler")
        self._cancel_btn.setIcon(QIcon(glyph("stop", TEXT, 16)))
        self._cancel_btn.setToolTip("Arrêter l'analyse")
        self._cancel_btn.setMinimumWidth(110)
        self._cancel_btn.clicked.connect(self._on_cancel)
        header.add_action(self._cancel_btn)
        root.addWidget(header)

        body = QVBoxLayout()
        body.setContentsMargins(PAGE_MARGIN, 4, PAGE_MARGIN, PAGE_MARGIN)
        body.setSpacing(14)
        root.addLayout(body, stretch=1)

        # ── Progression ────────────────────────────────────────────────────────
        prog_card = Card(name="ScanProgressPanel")
        prog_lay = QVBoxLayout(prog_card)
        prog_lay.setContentsMargins(20, 16, 20, 16)
        prog_lay.setSpacing(12)

        # The dial and the lamps show only the percentage the worker reports.
        dial_row = QHBoxLayout()
        dial_row.setSpacing(22)
        self._gauge = RingGauge(148)
        self._gauge.set_caption("Analyse")
        dial_row.addWidget(self._gauge, alignment=Qt.AlignmentFlag.AlignVCenter)
        right = QVBoxLayout()
        right.setSpacing(10)
        dial_row.addLayout(right, stretch=1)
        prog_lay.addLayout(dial_row)

        # Kept for scripts and accessibility: the same figure as text.
        self._pct_lbl = QLabel("0%")
        self._pct_lbl.hide()

        top = QHBoxLayout()
        top.setSpacing(10)
        self._state_led = Led("accent", 12)
        top.addWidget(self._state_led, alignment=Qt.AlignmentFlag.AlignVCenter)
        status_col = QVBoxLayout()
        status_col.setSpacing(2)
        self._status_lbl = QLabel("Initialisation…")
        self._status_lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 600;")
        self._status_lbl.setWordWrap(True)
        self._eta_lbl = QLabel("")
        self._eta_lbl.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        status_col.addWidget(self._status_lbl)
        status_col.addWidget(self._eta_lbl)
        top.addLayout(status_col, stretch=1)
        right.addStretch()
        right.addLayout(top)

        self._prog_bar = _ProgressBar()
        right.addWidget(self._prog_bar)

        stats_row = QHBoxLayout()
        stats_row.setSpacing(8)
        self._counter_lbl = QLabel("0 fichier détecté")
        self._counter_lbl.setStyleSheet(self._metric_style(strong=True))
        self._speed_lbl = QLabel("")
        self._speed_lbl.setStyleSheet(self._metric_style())
        self._speed_lbl.hide()
        self._elapsed_lbl = QLabel("")
        self._elapsed_lbl.setStyleSheet(self._metric_style())
        self._elapsed_lbl.hide()
        self._bad_lbl = QLabel("")
        self._bad_lbl.setStyleSheet(self._metric_style(warn=True))
        self._bad_lbl.hide()
        stats_row.addWidget(self._counter_lbl)
        stats_row.addWidget(self._elapsed_lbl)
        stats_row.addWidget(self._speed_lbl)
        stats_row.addWidget(self._bad_lbl)
        stats_row.addStretch()
        right.addLayout(stats_row)
        right.addStretch()
        body.addWidget(prog_card)

        # ── Bouton "Lancer le scan complet" ────────────────────────────────────
        self._deep_scan_btn = QPushButton("Lancer le scan complet")
        self._deep_scan_btn.setProperty("primary", True)
        self._deep_scan_btn.clicked.connect(self._on_switch_to_deep)
        self._deep_scan_btn.hide()
        body.addWidget(self._deep_scan_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        # ── Compteurs par categorie ────────────────────────────────────────────
        cat_row = QHBoxLayout()
        cat_row.setSpacing(8)
        self._cat_lbls: dict[str, QLabel] = {}
        for cat in ("Images", "Vidéos", "Audio", "Documents", "Archives", "Autres"):
            lbl = QLabel(f"{cat}: 0")
            lbl.setStyleSheet(self._category_style(active=False))
            self._cat_lbls[cat] = lbl
            cat_row.addWidget(lbl)
        cat_row.addStretch()
        body.addLayout(cat_row)

        # ── Fichiers trouves en temps reel ─────────────────────────────────────
        log_card = Card(name="ScanLogPanel")
        log_col = QVBoxLayout(log_card)
        log_col.setContentsMargins(0, 0, 0, 0)
        log_col.setSpacing(0)

        log_hdr = QHBoxLayout()
        log_hdr.setContentsMargins(18, 14, 18, 10)
        log_hdr.addWidget(section_title("Fichiers trouvés"))
        log_hdr.addStretch()
        log_hdr.addWidget(muted(f"Les {self._MAX_LOG_ROWS} derniers s'affichent ici"))
        log_col.addLayout(log_hdr)

        self._log_table = QTableWidget()
        self._log_table.setColumnCount(5)
        self._log_table.setHorizontalHeaderLabels(
            ["Type", "Nom du fichier", "Ext.", "Taille", "Statut"]
        )
        self._log_table.verticalHeader().hide()
        self._log_table.setShowGrid(False)
        self._log_table.setAlternatingRowColors(False)
        self._log_table.setWordWrap(False)
        self._log_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._log_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._log_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._log_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._log_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._log_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        self._log_table.setIconSize(QSize(18, 18))
        self._log_table.setStyleSheet(
            "QTableWidget {"
            f"  background-color: {SURFACE}; border: none;"
            f"  border-top: 1px solid {LINE};"
            "  border-bottom-left-radius: 4px; border-bottom-right-radius: 4px;"
            "}"
            "QTableWidget::item {"
            f"  border: none; border-bottom: 1px solid {HOVER}; padding: 0 10px;"
            "}"
        )
        header_view = self._log_table.horizontalHeader()
        header_view.setStretchLastSection(False)
        header_view.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header_view.setMinimumSectionSize(64)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self._log_table.setColumnWidth(0, 64)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self._log_table.setColumnWidth(4, 110)
        self._log_table.verticalHeader().setDefaultSectionSize(36)
        self._table_empty_lbl = QLabel(
            "Les fichiers trouvés apparaîtront ici pendant l'analyse.",
            self._log_table.viewport(),
        )
        self._table_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._table_empty_lbl.setStyleSheet(
            f"background-color: {SURFACE}; color: {MUTED}; font-size: 13px;"
        )
        self._update_table_empty_state()
        QTimer.singleShot(0, self._update_table_empty_state)
        log_col.addWidget(self._log_table, stretch=1)

        body.addWidget(log_card, stretch=1)

    # ── API publique ──────────────────────────────────────────────────────────

    @staticmethod
    def _metric_style(*, strong: bool = False, warn: bool = False) -> str:
        if warn:
            color, bg = WARN, WARN_BG
        elif strong:
            color, bg = ACCENT_TEXT, ACCENT_SOFT
        else:
            color, bg = SUB, NEUTRAL_BG
        weight = "600" if strong or warn else "500"
        return (
            f"color: {color}; background-color: {bg};"
            "border-radius: 3px; padding: 5px 10px;"
            f"font-size: 12px; font-weight: {weight};"
        )

    @staticmethod
    def _category_style(*, active: bool) -> str:
        color = ACCENT_TEXT if active else MUTED
        bg = ACCENT_SOFT if active else SURFACE
        border = ACCENT_SOFT2 if active else LINE2
        return (
            f"color: {color}; background-color: {bg};"
            f"border: 1px solid {border}; border-left: 3px solid {ACCENT if active else LINE2};"
            " border-radius: 3px;"
            "padding: 5px 10px; font-size: 12px; font-weight: 500;"
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_table_empty_state()

    def _position_table_empty_state(self) -> None:
        if hasattr(self, "_table_empty_lbl"):
            self._table_empty_lbl.setGeometry(self._log_table.viewport().rect())

    def _update_table_empty_state(self) -> None:
        self._position_table_empty_state()
        is_empty = self._log_table.rowCount() == 0
        self._table_empty_lbl.setVisible(is_empty)
        if is_empty:
            self._table_empty_lbl.raise_()

    def start_scan(self, disk: dict):
        self._disk        = disk
        self._found_count = 0
        self._bad_sectors = 0
        self._start_time  = time.monotonic()
        self._had_error   = False
        self._speed_buf.clear()
        self._flush_timer.stop()
        self._pending_rows.clear()
        self._log_table.setRowCount(0)
        self._update_table_empty_state()
        self._deep_scan_btn.hide()
        self._cat_counts = {k: 0 for k in self._cat_counts}
        for cat, lbl in self._cat_lbls.items():
            lbl.setText(f"{cat}: 0")
            lbl.setStyleSheet(self._category_style(active=False))

        self._prog_bar.set_value(0)
        self._prog_bar.set_paused(False)
        self._pct_lbl.setText("0%")
        self._gauge.set_value(0)
        self._gauge.set_state("run")
        self._gauge.set_caption("Analyse")
        self._state_led.set_state("accent", blink=True)

        self._status_lbl.setText("Initialisation…")
        self._counter_lbl.setText("0 fichier détecté")
        self._eta_lbl.setText("")
        self._speed_lbl.setText("")
        self._speed_lbl.hide()
        self._elapsed_lbl.setText("")
        self._elapsed_lbl.hide()
        self._bad_lbl.setText("")
        self._bad_lbl.hide()
        self._cancel_btn.setEnabled(True)
        self._pause_btn.setEnabled(True)
        self._pause_btn.setText("Pause")
        self._pause_btn.setIcon(QIcon(glyph("pause", TEXT, 16)))

        mode = disk.get("scan_mode", "deep")
        mode_lbl = "Scan rapide" if mode == "quick" else "Scan complet"
        self._title.setText(f"{mode_lbl} en cours…")
        dev  = disk.get("device", "")
        size = disk.get("size_gb", 0)
        self._disk_lbl.setText(f"{self._disk.get('name') or dev}  ·  {size} Go  ·  {mode_lbl}")

        if self._worker:
            self._detach_worker(self._worker)
            self._worker = None

        if mode == "demo" and not is_demo_enabled():
            self._on_error(t("scan.demo_disabled"))
            self._cancel_btn.setEnabled(False)
            self._pause_btn.setEnabled(False)
            return

        preloaded: list[dict] = []
        if mode == "deep":
            preloaded = self._maybe_resume_checkpoint(disk)

        simulate = mode == "demo" and is_demo_enabled()
        self._worker = ScanWorker(
            disk,
            simulate=simulate,
            preloaded_files=preloaded if preloaded else None,
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.status_text.connect(self._on_status)
        self._worker.files_batch_found.connect(self._on_batch)
        self._worker.finished.connect(self._on_finished)
        self._worker.error.connect(self._on_error)
        self._worker.start()
        self._elapsed_timer.start()

    # ── Checkpoint resume ─────────────────────────────────────────────────────

    def _maybe_resume_checkpoint(self, disk: dict) -> list[dict]:
        checkpoint_path = Path("logs") / "scan_checkpoint.json"
        if not checkpoint_path.exists():
            return []
        try:
            raw = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            files = raw if isinstance(raw, list) else raw.get("files", [])
            if not files:
                return []
            if files[0].get("device", "") != disk.get("device", ""):
                return []
            file_count = len(files)
        except Exception:
            return []

        dlg = QMessageBox(self)
        dlg.setWindowTitle("Scan interrompu détecté")
        dlg.setText(
            f"Une analyse précédente de {disk.get('device', '?')} a été interrompue.\n"
            f"{file_count} fichier(s) avaient déjà été trouvés.\n\n"
            "Les garder ? L'analyse repart du début ; les fichiers retrouvés "
            "une deuxième fois ne seront pas comptés en double."
        )
        dlg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        dlg.setDefaultButton(QMessageBox.StandardButton.Yes)
        if dlg.exec() != QMessageBox.StandardButton.Yes:
            return []

        plural = "s" if file_count > 1 else ""
        self._counter_lbl.setText(
            f"{file_count} fichier{plural} gardé{plural} de l'analyse précédente"
        )
        _log.info(
            "Checkpoint resume: %d files pre-loaded from %s",
            file_count, checkpoint_path,
        )
        return files

    # ── Slots du worker ───────────────────────────────────────────────────────

    def _on_progress(self, pct: int):
        self._prog_bar.set_value(pct)
        self._pct_lbl.setText(f"{pct}%")
        self._gauge.set_value(pct)
        self._update_eta(pct)

    def _on_status(self, text: str):
        self._status_lbl.setText(text)
        txt_low = text.lower()
        if "illisible" in txt_low or "sector" in txt_low or "bad" in txt_low:
            self._bad_sectors += 1
            self._bad_lbl.setText(f"{self._bad_sectors} zone(s) illisible(s)")
            self._bad_lbl.show()
        if text in (t("scan.quick_unavailable"), t("scan.quick_few_results")):
            device = self._disk.get("device", "?")
            _log.info(
                "Quick Scan insuffisant sur %s, proposition Deep Scan affichee.", device
            )
            self._deep_scan_btn.show()

    def _on_batch(self, batch: list):
        self._found_count += len(batch)
        for info in batch:
            cat = _category_of(info.get("type", "").upper())
            self._cat_counts[cat] = self._cat_counts.get(cat, 0) + 1
        self._pending_rows.extend(batch)
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_found(self) -> None:
        """Show the counters and the newest found files (see __init__)."""
        self._flush_timer.stop()
        plural = "s" if self._found_count > 1 else ""
        self._counter_lbl.setText(
            f"{self._found_count} fichier{plural} détecté{plural}"
        )
        for cat, lbl in self._cat_lbls.items():
            n = self._cat_counts.get(cat, 0)
            if n > 0:
                lbl.setText(f"{cat}: {n}")
                lbl.setStyleSheet(self._category_style(active=True))

        rows = list(self._pending_rows)
        self._pending_rows.clear()
        if not rows:
            return
        self._log_table.setUpdatesEnabled(False)
        try:
            for info in rows:
                ext        = info.get("type", "???").upper()
                name       = info.get("name", "inconnu")
                size_kb    = info.get("size_kb", 0)
                integrity  = info.get("integrity", 60)
                size_str   = (
                    f"{size_kb / 1024:.1f} Mo" if size_kb >= 1024
                    else f"{size_kb} Ko" if size_kb else "-"
                )
                self._append_log_row(name, ext, size_str, integrity)
            excess = self._log_table.rowCount() - self._MAX_LOG_ROWS
            if excess > 0:
                self._log_table.model().removeRows(0, excess)
        finally:
            self._log_table.setUpdatesEnabled(True)

        self._update_table_empty_state()
        self._log_table.scrollToBottom()

    def _append_log_row(
        self,
        name: str,
        ext: str,
        size_str: str,
        integrity: int,
    ) -> None:
        row = self._log_table.rowCount()
        self._log_table.insertRow(row)
        self._log_table.setRowHeight(row, 38)

        kind = _category_of(ext)
        type_item = QTableWidgetItem()
        type_item.setIcon(QIcon(glyph(_CAT_GLYPH[kind], SUB, 18)))
        type_item.setToolTip(f"{kind} · {ext}" if ext else kind)
        type_item.setFlags(type_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self._log_table.setItem(row, 0, type_item)

        name_item = self._table_item(name, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        name_item.setToolTip(name)
        self._log_table.setItem(row, 1, name_item)

        ext_item = self._table_item(ext or "-", Qt.AlignmentFlag.AlignCenter)
        ext_item.setToolTip(ext or "Extension inconnue")
        self._log_table.setItem(row, 2, ext_item)

        size_item = self._table_item(
            size_str,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
        )
        self._log_table.setItem(row, 3, size_item)

        status_text, status_color, status_bg = self._status_for_integrity(integrity)
        status_item = self._table_item(
            status_text,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
        )
        # The badge below shows the status; the item keeps the text for
        # sorting and accessibility but draws nothing.
        status_item.setForeground(QBrush(QColor(0, 0, 0, 0)))
        status_item.setToolTip(f"Intégrité estimée : {integrity}%")
        self._log_table.setItem(row, 4, status_item)

        status_badge = QLabel(status_text)
        status_badge.setFixedSize(74, 22)
        status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status_badge.setToolTip(f"Intégrité estimée : {integrity}%")
        status_badge.setStyleSheet(
            f"color: {status_color}; background-color: {status_bg};"
            "border-radius: 4px; font-size: 11px; font-weight: 600;"
        )
        status_wrap = QWidget()
        status_lay = QHBoxLayout(status_wrap)
        status_lay.setContentsMargins(10, 6, 10, 6)
        status_lay.addWidget(status_badge)
        status_lay.addStretch()
        self._log_table.setCellWidget(row, 4, status_wrap)
        self._update_table_empty_state()

    @staticmethod
    def _table_item(text: str, alignment: Qt.AlignmentFlag) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setTextAlignment(alignment)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        return item

    @staticmethod
    def _status_for_integrity(integrity: int) -> tuple[str, str, str]:
        # Same scale as the results screen (_integrity_label).
        if integrity >= 90:
            return "Excellent", OK, OK_BG
        if integrity >= 75:
            return "Bon", OK, OK_BG
        if integrity >= 60:
            return "Partiel", ACCENT_TEXT, ACCENT_SOFT
        return "Fragile", WARN, WARN_BG

    def _on_finished(self, files: list):
        self._flush_found()
        self._elapsed_timer.stop()
        self._prog_bar.set_value(100)
        self._pct_lbl.setText("100%")
        self._gauge.set_value(100)
        self._gauge.set_state("done")
        self._gauge.set_caption("Terminé")
        self._state_led.set_state("ok")
        self._cancel_btn.setEnabled(False)
        self._pause_btn.setEnabled(False)
        if not self._had_error:
            self._title.setText("Analyse terminée")
        self._eta_lbl.setText("")
        self.scan_finished.emit(files)

    def _on_error(self, msg: str):
        self._had_error = True
        self._elapsed_timer.stop()
        self._status_lbl.setText(f"Erreur : {msg}")
        self._title.setText("Erreur d'analyse")
        self._gauge.set_state("error")
        self._gauge.set_caption("Erreur")
        self._state_led.set_state("err")
        self._eta_lbl.setText("")
        self._cancel_btn.setEnabled(False)
        self._pause_btn.setEnabled(False)

    # ── Controles pause / annuler ─────────────────────────────────────────────

    def _on_pause(self):
        if not self._worker:
            return
        if self._worker.is_paused():
            self._worker.resume()
            self._prog_bar.set_paused(False)
            self._gauge.set_state("run")
            self._gauge.set_caption("Analyse")
            self._state_led.set_state("accent", blink=True)
            self.paused_changed.emit(False)
            self._pause_btn.setText("Pause")
            self._pause_btn.setIcon(QIcon(glyph("pause", TEXT, 16)))
            self._elapsed_timer.start()
        else:
            self._worker.pause()
            self._prog_bar.set_paused(True)
            self._gauge.set_state("pause")
            self._gauge.set_caption("En pause")
            self._state_led.set_state("warn")
            self.paused_changed.emit(True)
            self._pause_btn.setText("Reprendre")
            self._pause_btn.setIcon(QIcon(glyph("play", TEXT, 16)))
            self._elapsed_timer.stop()

    def _on_switch_to_deep(self):
        self._disk["scan_mode"] = "deep"
        self._deep_scan_btn.hide()
        self.start_scan(self._disk)

    def _on_cancel(self):
        self._elapsed_timer.stop()
        self._prog_bar.set_paused(False)
        self._state_led.set_state("off")
        self._eta_lbl.setText("")
        if self._worker:
            self._detach_worker(self._worker)
            self._worker = None
        self.scan_cancelled.emit()

    # ── Deconnexion propre sans bloquer l'UI ─────────────────────────────────

    def is_scanning(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    @staticmethod
    def _detach_worker(worker):
        try:
            worker.progress.disconnect()
            worker.status_text.disconnect()
            worker.files_batch_found.disconnect()
            worker.finished.disconnect()
            worker.error.disconnect()
        except RuntimeError:
            pass
        worker.stop()
        if worker.isRunning():
            worker.finished.connect(worker.deleteLater)
        else:
            worker.deleteLater()

    # ── ETA + chronometre ─────────────────────────────────────────────────────

    def _update_elapsed(self):
        elapsed = int(time.monotonic() - self._start_time)
        self._elapsed_lbl.show()
        if elapsed < 60:
            self._elapsed_lbl.setText(f"Durée : {elapsed} s")
        else:
            m, s = divmod(elapsed, 60)
            self._elapsed_lbl.setText(f"Durée : {m} min {s:02d} s")

    def _update_eta(self, pct: int):
        now = time.monotonic()
        self._speed_buf.append((now, pct))
        cutoff = now - 12.0
        while self._speed_buf and self._speed_buf[0][0] < cutoff:
            self._speed_buf.popleft()

        if pct >= 100:
            self._eta_lbl.setText("Finalisation…")
            return
        if len(self._speed_buf) < 3 or pct <= 0:
            return

        t0, p0 = self._speed_buf[0]
        t1, p1 = self._speed_buf[-1]
        dt = t1 - t0
        if dt < 1.0 or p1 <= p0:
            return

        speed = (p1 - p0) / dt
        remaining = 100 - p1
        if speed > 0 and remaining > 0:
            eta_s = int(remaining / speed)
            if eta_s < 86400:
                self._eta_lbl.setText(self._fmt_eta(eta_s))
        self._speed_lbl.show()
        self._speed_lbl.setText(f"{speed:.1f} % / s")

    @staticmethod
    def _fmt_eta(seconds: int) -> str:
        if seconds < 60:
            return f"Environ {seconds} s restantes"
        if seconds < 3600:
            m, s = divmod(seconds, 60)
            return f"Environ {m} min {s:02d} s restantes"
        h, rem = divmod(seconds, 3600)
        return f"Environ {h} h {rem // 60:02d} min restantes"
