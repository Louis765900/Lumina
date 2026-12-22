"""
Lumina v2.0 — Écran 2 : Résultats de scan
Grille de miniatures, filtres par type, recherche, sélection multiple,
extraction vers un dossier choisi par l'utilisateur.
"""

import contextlib
import datetime
import errno
import glob
import hashlib
import json
import logging
import os
import platform
import threading
import unicodedata
import xml.etree.ElementTree as ET

from PyQt6.QtCore import QEvent, QRectF, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.core.extraction import iter_recovered, plan_reads, recovery_relpath, unique_path
from app.core.platform import give_to_user, log_dir, make_dirs
from app.core.recovery import (
    default_recovery_dir,
    ensure_lumina_log,
    persist_recovery_dir,
    validate_recovery_destination,
)
from app.core.version import DISPLAY_VERSION, VERSION
from app.modules import is_module_enabled
from app.modules.search_filters import FilterCriteria, apply_filters
from app.ui.glyphs import glyph
from app.ui.palette import (
    ACCENT,
    ACCENT_SOFT,
    ACCENT_SOFT2,
    HOVER,
    LINE,
    MUTED,
    OK,
    SUB,
    SURFACE,
    TEXT,
    WARN,
    WARN_BG,
)
from app.ui.widgets import PAGE_MARGIN, PageHeader, badge, section_title

_HISTORY_PATH = os.path.join(log_dir(), "history.json")

# ── Logger ───────────────────────────────────────────────────────────────────
_log = logging.getLogger("lumina.recovery")
ensure_lumina_log()
_log.setLevel(logging.INFO)


# Types d'images pour lesquels Qt peut charger les bytes bruts directement
# TIFF est supporté nativement par Qt6 via libtiff.
_THUMB_IMAGE_TYPES = {"JPG", "JPEG", "PNG", "BMP", "GIF", "WEBP", "TIFF"}

# Groupes de types pour les filtres
_TYPE_GROUPS: dict[str, set[str]] = {
    "Images":    {"JPG","JPEG","PNG","BMP","GIF","TIFF","WEBP","HEIC","HEIF","PSD","SVG",
                  "CR2","CR3","NEF","ARW","DNG","ORF","RW2","RAF","PEF","SRW","AI","EPS","INDD",
                  "WMF"},
    "Vidéos":    {"MP4","MOV","MKV","AVI","FLV","WMV","MPG","M2TS","3GP","VOB","RM","MXF","MKA",
                  "WEBM","M2V","M4V","3G2","F4V","OGV","DAT"},
    "Audio":     {"MP3","WAV","FLAC","AAC","OGG","WMA","M4A","AIFF","OPUS","APE","WV","MP2","MID"},
    "Documents": {"PDF","DOC","DOCX","XLS","XLSX","PPT","PPTX","ODT","ODS","TXT",
                  "HTML","XML","RTF","EML","PST","VCF","ICS","DWG","ACCDB","MSG","VSD"},
    "Archives":  {"ZIP","RAR","7Z","GZ","BZ2","XZ","TAR","ISO","EPUB","CAB","SWF"},
    "Autres":    set(),   # tout le reste
}

_SYSTEM_TYPES: frozenset[str] = frozenset({
    "EXE", "DLL", "SYS", "MSI", "MSP", "MSU",
    "OCX", "COM", "SCR", "CPL", "PIF",
    "INF", "CAT", "INI",
    "DAT", "LOG", "TMP", "LNK", "PDB",
})


def _kind_glyph(ftype: str) -> str:
    """Icon name for a file type (used when there is no picture to show)."""
    for group, icon in (("Images", "image"), ("Vidéos", "video"), ("Audio", "audio"),
                        ("Documents", "report"), ("Archives", "archive")):
        if ftype in _TYPE_GROUPS[group]:
            return icon
    return "file"


def _integrity_color(pct: int) -> str:
    return OK if pct >= 90 else (ACCENT if pct >= 60 else WARN)


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def _integrity_label(pct: int) -> str:
    """Human-readable recoverability label for a given integrity percentage."""
    if pct >= 90:
        return "Excellent"
    if pct >= 75:
        return "Bon"
    if pct >= 60:
        return "Partiel"
    return "Fragmenté"


# ═══════════════════════════════════════════════════════════════════════════════
#  Miniature de fichier récupéré
# ═══════════════════════════════════════════════════════════════════════════════

class FileThumb(QWidget):
    selection_changed = pyqtSignal(bool)
    detail_requested  = pyqtSignal(dict)

    W, H = 160, 184
    _PIC_H = 112

    def __init__(self, info: dict, parent=None):
        super().__init__(parent)
        self.info       = info
        self._selected  = False

        self.setObjectName("FileThumb")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedSize(self.W, self.H)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._update_style()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)

        # ── Miniature ─────────────────────────────────────────────────────────
        self._thumb = _GradientThumb(info.get("type", "???").upper(), radius=7, round_bottom=False)
        self._thumb.setFixedSize(self.W - 2, self._PIC_H)
        lay.addWidget(self._thumb)

        # ── Infos ─────────────────────────────────────────────────────────────
        info_lay = QVBoxLayout()
        info_lay.setContentsMargins(11, 9, 11, 10)
        info_lay.setSpacing(3)

        full_name = info.get("name", "inconnu")
        name = full_name
        if len(name) > 20:
            name = name[:18] + "…"
        name_lbl = QLabel(name)
        name_lbl.setToolTip(full_name)
        self.setToolTip(full_name)
        name_lbl.setStyleSheet(f"color: {TEXT}; font-size: 12px; font-weight: 600;")

        size_kb    = info.get("size_kb", 0)
        size_str   = f"{size_kb / 1024:.1f} Mo" if size_kb >= 1024 else f"{size_kb} Ko"
        integrity  = info.get("integrity", 60)
        meta_lbl = QLabel(
            f"<span style='color:{MUTED}'>{size_str}</span>"
            f"<span style='color:{MUTED}'>  ·  </span>"
            f"<span style='color:{_integrity_color(integrity)}'>{_integrity_label(integrity)}</span>"
        )
        meta_lbl.setStyleSheet("font-size: 11px;")

        info_lay.addWidget(name_lbl)
        info_lay.addWidget(meta_lbl)
        lay.addLayout(info_lay)

        # ── Case à cocher (sur l'image, en haut à droite) ─────────────────────
        self._chk = QCheckBox(self._thumb)
        self._chk.setGeometry(self.W - 30, 8, 20, 20)
        self._chk.setCursor(Qt.CursorShape.ArrowCursor)
        self._chk.stateChanged.connect(self._on_check)

        # ── Pastilles : système de fichiers, supprimé / présent ───────────────
        y = self._PIC_H - 26
        x = 8
        if _from_filesystem(info):
            fs_tag = self._chip(info.get("fs", "MFT"), TEXT, "rgba(255,255,255,0.92)")
            fs_tag.setToolTip("Nom d'origine récupéré depuis le système de fichiers")
            fs_tag.move(x, y)
            x += fs_tag.width() + 4
        if info.get("deleted"):
            del_tag = self._chip("Supprimé", WARN, WARN_BG)
            del_tag.setToolTip("Fichier supprimé — son entrée est toujours lisible")
            del_tag.move(x, y)
        elif _from_filesystem(info):
            act_tag = self._chip("Présent", OK, "#E7F6EC")
            act_tag.setToolTip("Fichier toujours présent sur le disque")
            act_tag.move(x, y)

    def _chip(self, text: str, fg: str, bg: str) -> QLabel:
        lbl = QLabel(text, self._thumb)
        lbl.setStyleSheet(
            f"color: {fg}; background-color: {bg}; border-radius: 4px;"
            "padding: 1px 6px; font-size: 10px; font-weight: 600;"
        )
        lbl.adjustSize()
        return lbl

    def _update_style(self):
        if self._selected:
            self.setStyleSheet(
                "QWidget#FileThumb {"
                f"  background-color: {ACCENT_SOFT};"
                f"  border: 1px solid {ACCENT};"
                "  border-radius: 8px;"
                "}"
            )
        else:
            self.setStyleSheet(
                "QWidget#FileThumb {"
                f"  background-color: {SURFACE};"
                f"  border: 1px solid {LINE};"
                "  border-radius: 8px;"
                "}"
                f"QWidget#FileThumb:hover {{ border: 1px solid {ACCENT_SOFT2}; }}"
            )

    def _on_check(self, state):
        self._selected = state == Qt.CheckState.Checked.value
        self._update_style()
        self.selection_changed.emit(self._selected)

    def is_selected(self) -> bool:
        return self._chk.isChecked()

    def set_selected(self, v: bool):
        self._chk.setChecked(v)

    def set_real_thumb(self, pixmap: QPixmap):
        """Remplace l'icône par la vraie miniature image."""
        self._thumb.set_pixmap(pixmap)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.detail_requested.emit(self.info)
        super().mousePressEvent(e)


class _GradientThumb(QWidget):
    """Aperçu : la vraie image si elle a pu être lue, sinon l'icône du type."""

    def __init__(self, ftype: str, parent=None, radius: int = 8, round_bottom: bool = True):
        super().__init__(parent)
        self._ftype  = ftype
        self._pixmap: QPixmap | None = None
        self._radius = radius
        self._round_bottom = round_bottom
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def set_pixmap(self, px: QPixmap):
        """Affiche la vraie miniature (appelé depuis le thread principal)."""
        self._pixmap = px
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        r = float(self._radius)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h + (0 if self._round_bottom else r)), r, r)
        p.setClipPath(clip)

        if self._pixmap and not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                w, h,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = (w - scaled.width()) // 2
            y = (h - scaled.height()) // 2
            p.drawPixmap(x, y, scaled)
        else:
            p.fillRect(0, 0, w, h, QColor(HOVER))
            size = 34 if h >= 100 else 24
            icon = glyph(_kind_glyph(self._ftype), MUTED, size)
            p.drawPixmap(int((w - size) / 2), int(h / 2 - size + 4), icon)
            f = QFont(p.font())
            f.setPointSizeF(8.5)
            f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            p.setPen(QColor(SUB))
            p.drawText(QRectF(0, h / 2 + 10, w, 18), Qt.AlignmentFlag.AlignCenter, self._ftype)

        p.end()


# ═══════════════════════════════════════════════════════════════════════════════
#  Chargeur de miniatures (QThread)
# ═══════════════════════════════════════════════════════════════════════════════

class _ThumbnailLoader(QThread):
    """
    Charge les vraies miniatures pour les fichiers images en arrière-plan.
    Utilise QImage (thread-safe) ; la conversion en QPixmap se fait dans le
    thread principal via le signal ready.
    """
    ready = pyqtSignal(int, "PyQt_PyObject")   # (index visible, QImage)

    def __init__(self, indexed_files: list[tuple[int, dict]], parent=None):
        super().__init__(parent)
        self._files = indexed_files
        self._stop  = False

    def stop(self):
        self._stop = True

    def run(self):
        for idx, info in self._files:
            if self._stop:
                break
            device = info.get("device", "")
            if not device:
                continue
            try:
                dev = device.strip()
                if len(dev) == 2 and dev[1] == ":" and not dev.startswith("\\\\.\\"):
                    dev = f"\\\\.\\{dev[0].upper()}:"
                _ranges, expected = plan_reads(info)
                max_bytes = min(expected, 2 * 1024 * 1024)   # plafond 2 Mo
                if max_bytes < 64:
                    continue
                fd = os.open(dev, os.O_RDONLY | getattr(os, "O_BINARY", 0))
                try:
                    # Follow the data runs: a fragmented photo is not contiguous.
                    parts: list[bytes] = []
                    got = 0
                    for chunk in iter_recovered(fd, info):
                        parts.append(chunk)
                        got += len(chunk)
                        if got >= max_bytes:
                            break
                    data = b"".join(parts)[:max_bytes]
                finally:
                    os.close(fd)
                img = QImage()
                if img.loadFromData(data):
                    self.ready.emit(idx, img)
            except Exception:
                pass


# ═══════════════════════════════════════════════════════════════════════════════
#  Worker d'extraction (QThread)
# ═══════════════════════════════════════════════════════════════════════════════

def _open_in_system(path: str) -> None:
    """Open a file or folder with the system's default application."""
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def _from_filesystem(info: dict) -> bool:
    """Whether the record comes from a filesystem (original name) and not carving."""
    return bool(info.get("fs")) and str(info.get("source") or "") not in (
        "",
        "carver",
        "native_carver",
    )


class _ExtractionWorker(QThread):
    progress = pyqtSignal(int, str)    # (n_done, current_name)
    file_progress = pyqtSignal(int, str, int)  # (index, current_name, percent)
    finished = pyqtSignal(int, int)    # (n_ok, n_fail)

    _CHUNK    = 1 << 20                 # 1 MiB — balances RAM use and cancel latency

    def __init__(self, files: list[dict], dest: str, parent=None):
        super().__init__(parent)
        self._files = files
        self._dest  = dest
        self._stop  = threading.Event()

    def stop(self) -> None:
        """Request cooperative cancellation from the UI thread."""
        self._stop.set()

    def run(self):
        ok = fail = 0
        for i, info in enumerate(self._files):
            if self._stop.is_set():
                break
            name = info.get("name", f"recovered_{i}")
            self.progress.emit(i, name)
            self.file_progress.emit(i, name, 0)
            try:
                self._extract(info, lambda pct, idx=i, n=name: self.file_progress.emit(idx, n, pct))
                ok += 1
                _log.info("Extracted: %s → %s", name, self._dest)
            except InterruptedError:
                _log.info("Extraction cancelled: %s", name)
                break
            except Exception as exc:
                fail += 1
                _log.warning("Extraction failed for %s: %s", name, exc)
        self.finished.emit(ok, fail)

    @staticmethod
    def _partial_dest_path(dest_path: str) -> str:
        root, ext = os.path.splitext(dest_path)
        candidate = f"{root}_PARTIEL{ext}"
        n = 2
        while os.path.exists(candidate):
            candidate = f"{root}_PARTIEL_{n}{ext}"
            n += 1
        return candidate

    @classmethod
    def _mark_partial(cls, info: dict, dest_path: str, written: int, expected: int, reason: str) -> str:
        final_path = dest_path
        if written > 0 and os.path.exists(dest_path):
            final_path = cls._partial_dest_path(dest_path)
            os.replace(dest_path, final_path)
        info["partial"] = True
        info["partial_reason"] = reason
        info["extracted_name"] = os.path.basename(final_path)
        info["extracted_size"] = written
        info["expected_size"] = expected
        return final_path

    def _extract(self, info: dict, progress_cb=None):
        rel_path = recovery_relpath(info)
        dest_path = unique_path(os.path.join(self._dest, rel_path))
        make_dirs(os.path.dirname(dest_path) or self._dest)

        # Fichier simulé : pas de vraies données brutes disponibles
        if info.get("simulated"):
            with open(dest_path, "wb") as f:
                ext = info.get("type", "BIN").lower()
                f.write(
                    f"[Fichier simulé — scan de démonstration]\n"
                    f"Nom: {info.get('name','?')}\n"
                    f"Type: {ext}\n"
                    f"Taille estimée: {info.get('size_kb',0)} Ko\n"
                    f"Intégrité: {info.get('integrity',0)}%\n".encode()
                )
            info["extracted_name"] = os.path.basename(dest_path)
            return

        # Fichier réel : extraction depuis le disque brut
        device  = info.get("device", "")
        if not device:
            raise ValueError("Périphérique source inconnu")

        # Convertir en chemin brut Windows si nécessaire
        dev = device.strip()
        logical_drive = dev.rstrip("\\/")
        if len(logical_drive) == 2 and logical_drive[1] == ":" and not dev.startswith("\\\\.\\"):
            dev = f"\\\\.\\{dev[0].upper()}:"

        # Filesystem files are read fragment by fragment (data_runs); carved
        # files from their offset. Reads are sector-aligned for raw devices.
        _ranges, keep = plan_reads(info)

        # Streaming read + incremental SHA-256 — single disk pass, bounded RAM.
        sha = hashlib.sha256()
        written = 0
        cancelled = False
        fd = os.open(dev, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            try:
                with open(dest_path, "wb") as out:
                    give_to_user(dest_path)
                    for chunk in iter_recovered(fd, info, self._CHUNK):
                        if self._stop.is_set():
                            cancelled = True
                            break
                        out.write(chunk)
                        sha.update(chunk)
                        written += len(chunk)
                        if progress_cb and keep:
                            progress_cb(min(100, int(written * 100 / keep)))
            except OSError as exc:
                reason = (
                    "Espace insuffisant sur le disque de destination"
                    if exc.errno == errno.ENOSPC
                    else f"Erreur de lecture/ecriture: {exc}"
                )
                self._mark_partial(info, dest_path, written, keep, reason)
                raise
        finally:
            os.close(fd)

        info["sha256"]         = sha.hexdigest()
        info["extracted_name"] = os.path.relpath(dest_path, self._dest)
        info["extracted_size"] = written
        info["expected_size"]  = keep
        if cancelled:
            self._mark_partial(info, dest_path, written, keep, "Extraction annulee")
            raise InterruptedError("cancelled")
        if written < keep:
            self._mark_partial(
                info,
                dest_path,
                written,
                keep,
                "Source terminee avant la taille attendue",
            )
            _log.warning(
                "Extraction partielle: %s (%d/%d bytes)",
                info.get("name", "?"),
                written,
                keep,
            )
        elif progress_cb:
            progress_cb(100)


# ═══════════════════════════════════════════════════════════════════════════════
#  Panneau de détail latéral
# ═══════════════════════════════════════════════════════════════════════════════

class _FileDetailPanel(QWidget):
    recover_requested = pyqtSignal(dict)
    closed            = pyqtSignal()

    WIDTH = 300

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FileDetailPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(self.WIDTH)
        self.setStyleSheet(
            f"QWidget#FileDetailPanel {{ background-color: {SURFACE}; border-left: 1px solid {LINE}; }}"
        )
        self._info: dict = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 20)
        root.setSpacing(0)

        # ── En-tete ───────────────────────────────────────────────────────────
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.addWidget(section_title("Détails"), stretch=1)
        close_btn = QPushButton()
        close_btn.setProperty("flat", True)
        close_btn.setIcon(QIcon(glyph("close", SUB, 16)))
        close_btn.setFixedSize(28, 28)
        close_btn.setToolTip("Fermer")
        close_btn.clicked.connect(self.closed.emit)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)
        root.addSpacing(10)

        # Everything between the title and the button scrolls: a file found
        # in a filesystem has a dozen rows of details.
        body_scroll = QScrollArea()
        body_scroll.setWidgetResizable(True)
        body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body_w = QWidget()
        body = QVBoxLayout(body_w)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body_scroll.setWidget(body_w)
        root.addWidget(body_scroll, stretch=1)
        root.addSpacing(12)
        outer = root
        root = body

        # ── Miniature ─────────────────────────────────────────────────────────
        self._preview = _GradientThumb("???")
        self._preview.setFixedHeight(160)
        root.addWidget(self._preview)
        root.addSpacing(14)

        # ── Nom ───────────────────────────────────────────────────────────────
        self._name_lbl = QLabel()
        self._name_lbl.setWordWrap(True)
        self._name_lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 600;")
        root.addWidget(self._name_lbl)
        root.addSpacing(6)

        # Badge type
        self._type_lbl = badge("", "accent")
        root.addWidget(self._type_lbl, alignment=Qt.AlignmentFlag.AlignLeft)
        root.addSpacing(14)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background-color: {LINE}; border: 0px;")
        root.addWidget(sep)
        root.addSpacing(12)

        # ── Métadonnées ───────────────────────────────────────────────────────
        self._meta_widget = QWidget()
        self._meta_lay = QVBoxLayout(self._meta_widget)
        self._meta_lay.setContentsMargins(0, 0, 0, 0)
        self._meta_lay.setSpacing(8)
        root.addWidget(self._meta_widget)
        root.addSpacing(16)

        # ── Barre d'integrite ─────────────────────────────────────────────────
        int_row = QHBoxLayout()
        int_lbl = QLabel("Intégrité estimée")
        int_lbl.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        self._int_pct_lbl = QLabel("-")
        self._int_pct_lbl.setStyleSheet(f"color: {ACCENT}; font-size: 12px; font-weight: 600;")
        int_row.addWidget(int_lbl, stretch=1)
        int_row.addWidget(self._int_pct_lbl)
        root.addLayout(int_row)
        root.addSpacing(6)

        self._int_bar = QProgressBar()
        self._int_bar.setFixedHeight(6)
        self._int_bar.setTextVisible(False)
        self._int_bar.setRange(0, 100)
        root.addWidget(self._int_bar)
        root.addStretch()
        root = outer

        # ── Bouton Recuperer ──────────────────────────────────────────────────
        self._recover_btn = QPushButton("Récupérer ce fichier")
        self._recover_btn.setProperty("primary", True)
        self._recover_btn.setIcon(QIcon(glyph("download", "#FFFFFF", 16)))
        self._recover_btn.setMinimumHeight(34)
        self._recover_btn.clicked.connect(lambda: self.recover_requested.emit(self._info))
        root.addWidget(self._recover_btn)

    def show_file(self, info: dict, pixmap: QPixmap | None = None):
        self._info = info
        ftype = info.get("type", "???").upper()

        # Miniature
        self._preview._ftype  = ftype
        self._preview._pixmap = pixmap
        self._preview.update()

        # Nom
        self._name_lbl.setText(info.get("name", "Inconnu"))

        # Badge type
        self._type_lbl.setText(ftype)
        self._type_lbl.adjustSize()

        # Métadonnées
        while self._meta_lay.count():
            item = self._meta_lay.takeAt(0)
            if w := item.widget():
                w.hide()
                w.deleteLater()

        size_kb  = info.get("size_kb", 0)
        size_str = f"{size_kb / 1024:.1f} Mo" if size_kb >= 1024 else f"{size_kb} Ko"
        offset   = info.get("offset", 0)
        device   = info.get("device", "—")

        rows: list[tuple[str, str, str]] = [
            ("Taille",  size_str),
            ("Source",  device),
            ("Position", f"0x{offset:X}" if offset else "-"),
            ("Mode",    "Simulation" if info.get("simulated") else "Réel"),
        ]
        if _from_filesystem(info):
            deleted = info.get("deleted", False)
            statut  = "Supprimé" if deleted else "Actif"
            rows.append(("Statut",  statut))
            rows.append(("Origine", f"Nom d'origine ({info.get('fs', 'MFT')})"))
        if mft_path := info.get("mft_path"):
            rows.append(("Chemin",  mft_path))
        if fs_name := info.get("fs"):
            rows.append(("Système", fs_name))
        if part := info.get("partition"):
            rows.append(("Partition", str(part)))
        if modified := info.get("modified"):
            rows.append(("Modifié", str(modified).replace("T", " ")))
        if snapshot := info.get("snapshot"):
            rows.append(("Instantané", str(snapshot)))
        if (runs := info.get("data_runs")) and len(runs) > 1:
            rows.append(("Morceaux", f"{len(runs)} fragments"))

        for lbl_text, val_text in rows:
            row_w = QWidget()
            row_h = QHBoxLayout(row_w)
            row_h.setContentsMargins(0, 0, 0, 0)
            row_h.setSpacing(10)
            lbl_w = QLabel(lbl_text)
            lbl_w.setFixedWidth(72)
            lbl_w.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            lbl_w.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
            val_w = QLabel(val_text)
            val_w.setWordWrap(True)
            val_w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            val_w.setStyleSheet(f"color: {TEXT}; font-size: 12px;")
            row_h.addWidget(lbl_w)
            row_h.addWidget(val_w, stretch=1)
            self._meta_lay.addWidget(row_w)

        # Integrite
        integrity = info.get("integrity", 0)
        int_text  = _integrity_label(integrity)
        self._int_pct_lbl.setText(f"{integrity} %  ·  {int_text}")
        int_col = _integrity_color(integrity)
        self._int_pct_lbl.setStyleSheet(f"color: {int_col}; font-size: 12px; font-weight: 600;")
        self._int_bar.setValue(integrity)
        self._int_bar.setStyleSheet(
            "QProgressBar { background-color: #E7EAEE; border: none; border-radius: 3px; }"
            f"QProgressBar::chunk {{ background-color: {int_col}; border-radius: 3px; }}"
        )
        self.show()


# ═══════════════════════════════════════════════════════════════════════════════
#  Écran de résultats
# ═══════════════════════════════════════════════════════════════════════════════

class ResultsScreen(QWidget):
    new_scan_requested = pyqtSignal()

    _PAGE_SIZE = 500

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_files: list[dict]      = []
        self._thumbs:    list[FileThumb]  = []
        # Selection by file (id of its dict), kept across pages, filters and
        # searches: "Tout sélectionner" can then take thousands of files that
        # are not on screen.
        self._selected_ids: set[int]     = set()
        self._visible_files: list[dict]  = []
        self._bulk_selecting = False
        self._active_filter  = "Tous"
        self._search_text    = ""
        self._sort_key       = "integrity"
        self._hide_system    = False
        self._thumb_loader: _ThumbnailLoader | None = None
        self._displayed_count: int = 0
        self._last_grid_cols: int = 0
        self._search_filters_enabled = is_module_enabled("search-filters")
        self._reporting_suite_enabled = is_module_enabled("reporting-suite")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── En-tete ───────────────────────────────────────────────────────────
        header = PageHeader("Fichiers récupérables", " ")
        self._title_lbl = header.title
        self._count_lbl = header.subtitle

        # Bouton "Rapport" avec menu HTML / DFXML
        export_btn = QPushButton("Rapport")
        export_btn.setIcon(QIcon(glyph("report", TEXT, 16)))
        export_menu = QMenu(export_btn)
        act_html = QAction("Rapport HTML", export_menu)
        act_html.triggered.connect(self._on_export)
        export_menu.addAction(act_html)
        act_dfxml = QAction("Rapport DFXML (expertise)", export_menu)
        act_dfxml.triggered.connect(self._on_export_dfxml)
        export_menu.addAction(act_dfxml)
        export_btn.setMenu(export_menu)
        header.add_action(export_btn)

        new_btn = QPushButton("Nouveau scan")
        new_btn.setIcon(QIcon(glyph("refresh", TEXT, 16)))
        new_btn.clicked.connect(self.new_scan_requested)
        header.add_action(new_btn)
        root.addWidget(header)

        # What the scan could not read, and why (encrypted volume, unplugged disk).
        self._notice_lbl = QLabel()
        self._notice_lbl.setWordWrap(True)
        self._notice_lbl.setStyleSheet(
            f"color: {TEXT}; background-color: {WARN_BG}; border: 1px solid #F3D9AE;"
            f"border-radius: 8px; padding: 10px 14px; margin: 0 {PAGE_MARGIN}px 12px {PAGE_MARGIN}px;"
        )
        self._notice_lbl.hide()
        root.addWidget(self._notice_lbl)

        # ── Filtres, tri et recherche ─────────────────────────────────────────
        filter_bar = QWidget()
        filter_bar.setObjectName("ResultsFilterBar")
        filter_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        filter_bar.setStyleSheet(
            f"QWidget#ResultsFilterBar {{ border-bottom: 1px solid {LINE}; }}"
        )
        # Tabs on the left, sort and search on the right; when the window is
        # too narrow for both, sort and search go to a second line.
        self._filter_bar = filter_bar
        self._filter_grid = QGridLayout(filter_bar)
        self._filter_grid.setContentsMargins(PAGE_MARGIN - 8, 0, PAGE_MARGIN, 0)
        self._filter_grid.setHorizontalSpacing(10)
        self._filter_grid.setVerticalSpacing(0)
        self._filter_tabs = QWidget()
        tabs = QHBoxLayout(self._filter_tabs)
        tabs.setContentsMargins(0, 0, 0, 0)
        tabs.setSpacing(2)
        self._filter_tools = QWidget()
        fb = QHBoxLayout(self._filter_tools)
        fb.setContentsMargins(0, 0, 0, 0)
        fb.setSpacing(0)

        self._filter_btns: dict[str, QPushButton] = {}
        for label in ("Tous", "Images", "Vidéos", "Audio", "Documents", "Archives", "Autres"):
            btn = QPushButton(label)
            btn.setFixedHeight(40)
            btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _, lbl=label: self._set_filter(lbl))
            self._filter_btns[label] = btn
            tabs.addWidget(btn)

        sort_lbl = QLabel("Trier par")
        sort_lbl.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        fb.addWidget(sort_lbl)
        fb.addSpacing(6)
        self._sort_combo = QComboBox()
        self._sort_combo.addItems(["Intégrité", "Taille", "Nom A-Z", "Type"])
        self._sort_combo.setMinimumWidth(120)
        self._sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        fb.addWidget(self._sort_combo)
        fb.addSpacing(10)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Rechercher un nom…")
        self._search.addAction(
            QIcon(glyph("search", MUTED, 16)), QLineEdit.ActionPosition.LeadingPosition
        )
        self._search.setClearButtonEnabled(True)
        self._search.setFixedWidth(230)
        self._search.textChanged.connect(self._on_search)
        fb.addWidget(self._search)

        self._filter_two_lines: bool | None = None
        self._arrange_filter_bar()
        filter_bar.installEventFilter(self)

        self._update_filter_styles()
        root.addWidget(filter_bar)

        # ── Grille de resultats ───────────────────────────────────────────────
        scroll = QScrollArea()
        self._grid_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        self._grid_widget = QWidget()
        self._grid = QGridLayout(self._grid_widget)
        self._grid.setContentsMargins(PAGE_MARGIN, 18, PAGE_MARGIN, 18)
        self._grid.setSpacing(12)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        scroll.setWidget(self._grid_widget)
        # The viewport also shrinks when the detail panel opens.
        scroll.viewport().installEventFilter(self)

        # ── Panneau de detail lateral ─────────────────────────────────────────
        self._detail_panel = _FileDetailPanel()
        self._detail_panel.hide()
        self._detail_panel.closed.connect(self._detail_panel.hide)
        self._detail_panel.recover_requested.connect(self._on_detail_recover)

        main_area = QWidget()
        main_lay = QHBoxLayout(main_area)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)
        main_lay.addWidget(scroll, stretch=1)
        main_lay.addWidget(self._detail_panel)
        root.addWidget(main_area, stretch=1)

        # ── Message "aucun resultat" ───────────────────────────────────────────
        self._empty_lbl = QLabel("Aucun fichier trouvé pour ce filtre.")
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setStyleSheet(f"color: {SUB}; font-size: 13px; padding: 40px;")
        self._empty_lbl.hide()
        root.addWidget(self._empty_lbl)

        # ── Bouton "Charger X fichiers de plus" ───────────────────────────────
        self._load_more_btn = QPushButton()
        self._load_more_btn.clicked.connect(self._load_more)
        self._load_more_btn.hide()

        load_more_wrap = QWidget()
        load_more_lay = QHBoxLayout(load_more_wrap)
        load_more_lay.setContentsMargins(PAGE_MARGIN, 0, PAGE_MARGIN, 10)
        load_more_lay.addStretch()
        load_more_lay.addWidget(self._load_more_btn)
        load_more_lay.addStretch()
        root.addWidget(load_more_wrap)
        self._load_more_wrap = load_more_wrap

        # ── Barre d'action : selection et recuperation ────────────────────────
        action_bar = QWidget()
        action_bar.setObjectName("ResultsActionBar")
        action_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        action_bar.setStyleSheet(
            f"QWidget#ResultsActionBar {{ background-color: {SURFACE}; border-top: 1px solid {LINE}; }}"
        )
        ab = QHBoxLayout(action_bar)
        ab.setContentsMargins(PAGE_MARGIN, 10, PAGE_MARGIN, 10)
        ab.setSpacing(10)

        self._sel_all_btn = QPushButton("Tout sélectionner")
        self._sel_all_btn.clicked.connect(self._select_all)
        ab.addWidget(self._sel_all_btn)

        self._sys_toggle = QCheckBox("Masquer les fichiers système")
        self._sys_toggle.setToolTip("Masquer les fichiers système (EXE, DLL, SYS, TMP…)")
        self._sys_toggle.toggled.connect(self._on_sys_toggle)
        ab.addSpacing(6)
        self._sys_toggle.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        ab.addWidget(self._sys_toggle)

        self._sel_info_lbl = QLabel("Aucun fichier sélectionné")
        self._sel_info_lbl.setStyleSheet(f"color: {SUB}; font-size: 12px;")
        # On a narrow window the count wraps instead of squeezing the checkbox.
        self._sel_info_lbl.setWordWrap(True)
        self._sel_info_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        ab.addWidget(self._sel_info_lbl, stretch=1)
        ab.addSpacing(6)

        self._recover_btn = QPushButton("Récupérer")
        self._recover_btn.setProperty("primary", True)
        self._recover_btn.setIcon(QIcon(glyph("download", "#FFFFFF", 16)))
        self._recover_btn.setMinimumWidth(150)
        self._recover_btn.setMinimumHeight(34)
        self._recover_btn.clicked.connect(self._on_recover)
        self._recover_btn.setEnabled(False)
        ab.addWidget(self._recover_btn)
        root.addWidget(action_bar)

    # ── API publique ──────────────────────────────────────────────────────────

    def load_results(self, files: list[dict], notices: list[str] | None = None):
        self._notice_lbl.setText("\n".join(dict.fromkeys(notices or ())))
        self._notice_lbl.setVisible(bool(notices))
        self._all_files = files
        self._selected_ids = set()
        self._displayed_count = 0
        self._hide_system = False
        self._sys_toggle.blockSignals(True)
        self._sys_toggle.setChecked(False)
        self._sys_toggle.blockSignals(False)
        n = len(files)
        if n == 0:
            self._count_lbl.setText("Aucun fichier récupérable trouvé sur ce disque.")
            self._title_lbl.setText("Aucun résultat")
        else:
            plural = "s" if n > 1 else ""
            self._count_lbl.setText(
                f"{n:,} fichier{plural} trouvé{plural}".replace(",", "\u202f")
                + " — cochez ce que vous voulez récupérer, puis cliquez sur Récupérer."
            )
            self._title_lbl.setText("Fichiers récupérables")
        self._active_filter = "Tous"
        self._search_text   = ""
        self._search.clear()
        self._update_filter_counts()
        self._update_filter_styles()
        self._rebuild_grid()
        self._save_to_history(files)

    def _save_to_history(self, files: list[dict]):
        """Ajoute cette session à logs/history.json et sauvegarde la liste complète."""
        device = files[0].get("device", "—") if files else "—"
        ts = datetime.datetime.now()
        scan_fname = f"scan_{ts.strftime('%Y%m%d_%H%M%S')}.json"
        scan_path  = os.path.join(os.path.dirname(_HISTORY_PATH), scan_fname)
        entry = {
            "date":       ts.isoformat(timespec="seconds"),
            "device":     device,
            "file_count": len(files),
            "simulated":  bool(files and files[0].get("simulated")),
            "scan_file":  scan_path,
        }
        try:
            make_dirs(os.path.dirname(_HISTORY_PATH))
            with open(scan_path, "w", encoding="utf-8") as fh:
                json.dump(files, fh, ensure_ascii=False)
            try:
                with open(_HISTORY_PATH, encoding="utf-8") as fh:
                    history = json.load(fh)
            except Exception:
                history = []
            history.insert(0, entry)
            history = history[:20]
            with open(_HISTORY_PATH, "w", encoding="utf-8") as fh:
                json.dump(history, fh, ensure_ascii=False, indent=2)
            give_to_user(scan_path)
            give_to_user(_HISTORY_PATH)
            # Purge orphan scan_*.json not referenced by any history entry
            referenced = {e.get("scan_file") for e in history}
            logs_dir = os.path.dirname(_HISTORY_PATH)
            for orphan in glob.glob(os.path.join(logs_dir, "scan_*.json")):
                if orphan not in referenced and orphan != scan_path:
                    with contextlib.suppress(OSError):
                        os.remove(orphan)
        except Exception:
            pass   # échec silencieux

    # ── Filtres & recherche ───────────────────────────────────────────────────

    def _on_sys_toggle(self, checked: bool):
        self._hide_system = checked
        self._displayed_count = 0
        self._rebuild_grid()

    def _set_filter(self, label: str):
        self._active_filter = label
        self._displayed_count = 0
        self._update_filter_styles()
        self._rebuild_grid()

    def _on_search(self, text: str):
        self._search_text = _normalize(text)
        self._displayed_count = 0
        self._rebuild_grid()

    def _on_sort_changed(self, idx: int):
        self._sort_key = ("integrity", "size", "name", "type")[idx]
        self._displayed_count = 0
        self._rebuild_grid()

    def _update_filter_counts(self):
        """Met à jour les labels des boutons de filtre avec le nombre de fichiers par catégorie."""
        counts: dict[str, int] = {lbl: 0 for lbl in self._filter_btns}
        counts["Tous"] = len(self._all_files)
        for f in self._all_files:
            ftype = f.get("type", "").upper()
            matched = False
            for group, types in _TYPE_GROUPS.items():
                if types and ftype in types:
                    counts[group] = counts.get(group, 0) + 1
                    matched = True
                    break
            if not matched:
                counts["Autres"] = counts.get("Autres", 0) + 1
        for lbl, btn in self._filter_btns.items():
            c = counts.get(lbl, 0)
            btn.setText(f"{lbl} ({c})" if c > 0 else lbl)
        self._filter_tabs.adjustSize()
        self._arrange_filter_bar()

    def _update_filter_styles(self):
        for label, btn in self._filter_btns.items():
            active = label == self._active_filter
            color = ACCENT if active else SUB
            line = ACCENT if active else "transparent"
            weight = 600 if active else 500
            btn.setStyleSheet(
                "QPushButton {"
                f"  background: transparent; color: {color}; border: none;"
                f"  border-bottom: 2px solid {line}; border-radius: 0px;"
                f"  padding: 0 10px; font-size: 13px; font-weight: {weight};"
                "}"
                f"QPushButton:hover {{ color: {TEXT if not active else ACCENT}; }}"
            )

    def _filtered_files(self) -> list[dict]:
        if self._search_filters_enabled:
            return apply_filters(
                self._all_files,
                FilterCriteria(
                    query=self._search_text,
                    group=self._active_filter,
                    hide_system=self._hide_system,
                    sort_key=self._sort_key,
                ),
                type_groups=_TYPE_GROUPS,
                system_types=_SYSTEM_TYPES,
            )

        result = []
        for f in self._all_files:
            ftype = f.get("type", "").upper()

            # Filtre fichiers système
            if self._hide_system and ftype in _SYSTEM_TYPES:
                continue

            # Filtre par catégorie
            if self._active_filter != "Tous":
                group = _TYPE_GROUPS.get(self._active_filter, set())
                if self._active_filter == "Autres":
                    in_any = any(ftype in g for g in _TYPE_GROUPS.values() if g)
                    if in_any:
                        continue
                elif ftype not in group:
                    continue

            # Filtre par recherche
            if self._search_text:
                name_norm = _normalize(f.get("name", ""))
                if self._search_text not in name_norm:
                    continue

            result.append(f)

        # Tri
        if self._sort_key == "integrity":
            result.sort(key=lambda f: f.get("integrity", 0), reverse=True)
        elif self._sort_key == "size":
            result.sort(key=lambda f: f.get("size_kb", 0), reverse=True)
        elif self._sort_key == "name":
            result.sort(key=lambda f: f.get("name", "").lower())
        elif self._sort_key == "type":
            result.sort(key=lambda f: f.get("type", ""))

        return result

    # ── Construction de la grille ─────────────────────────────────────────────

    def _rebuild_grid(self):
        # Supprimer les anciennes miniatures
        for thumb in self._thumbs:
            thumb.setParent(None)
            thumb.deleteLater()
        self._thumbs.clear()

        while self._grid.count():
            item = self._grid.takeAt(0)
            if w := item.widget():
                w.hide()
                w.deleteLater()

        visible = self._filtered_files()
        self._visible_files = visible

        if not visible:
            if not self._all_files:
                self._empty_lbl.setText(
                    "Aucun fichier récupérable n'a été trouvé.\n"
                    "Essayez le scan complet pour une analyse approfondie."
                )
            else:
                self._empty_lbl.setText("Aucun fichier ne correspond à ce filtre ou à cette recherche.")
            self._empty_lbl.show()
            self._load_more_btn.hide()
            self._on_selection_changed(False)
            return

        self._empty_lbl.hide()

        # Pagination : on affiche au plus _displayed_count fichiers.
        # Si _displayed_count == 0, on initialise à _PAGE_SIZE.
        if self._displayed_count == 0:
            self._displayed_count = self._PAGE_SIZE

        to_display = visible[: self._displayed_count]
        reste = len(visible) - len(to_display)

        cols = self._grid_column_count()
        self._last_grid_cols = cols
        for i, info in enumerate(to_display):
            thumb = FileThumb(info)
            if id(info) in self._selected_ids:
                thumb.set_selected(True)
            thumb.selection_changed.connect(
                lambda checked, f=info: self._on_thumb_toggled(f, checked)
            )
            thumb.detail_requested.connect(self._on_detail_requested)
            self._thumbs.append(thumb)
            self._grid.addWidget(thumb, i // cols, i % cols)

        self._on_selection_changed(False)   # mettre à jour le bouton Récupérer

        # Bouton "Charger X fichiers de plus"
        if reste > 0:
            plural = "s" if reste > 1 else ""
            self._load_more_btn.setText(f"Charger {reste} fichier{plural} de plus")
            self._load_more_btn.show()
            self._load_more_wrap.show()
        else:
            self._load_more_btn.hide()

        # ── Chargement asynchrone des vraies miniatures images ───────────────
        if self._thumb_loader:
            self._thumb_loader.stop()
            self._thumb_loader.finished.connect(self._thumb_loader.deleteLater)
            self._thumb_loader = None

        image_items = [
            (i, info) for i, info in enumerate(to_display)
            if info.get("type", "").upper() in _THUMB_IMAGE_TYPES
            and not info.get("simulated")
            and info.get("device")
        ]
        if image_items:
            self._thumb_loader = _ThumbnailLoader(image_items)
            self._thumb_loader.ready.connect(self._on_thumb_ready)
            self._thumb_loader.start()

    def _grid_column_count(self) -> int:
        spacing = self._grid.spacing()
        margins = self._grid.contentsMargins()
        available = max(1, self._grid_scroll.viewport().width() - margins.left() - margins.right() + spacing)
        return max(1, min(8, available // (FileThumb.W + spacing)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._all_files and self._grid_column_count() != self._last_grid_cols:
            QTimer.singleShot(0, self._reflow_grid)

    def _arrange_filter_bar(self) -> None:
        m = self._filter_grid.contentsMargins()
        needed = (
            self._filter_tabs.sizeHint().width() + self._filter_tools.sizeHint().width()
            + m.left() + m.right() + 24
        )
        two = self._filter_bar.width() < needed
        if two == self._filter_two_lines:
            return
        self._filter_two_lines = two
        grid = self._filter_grid
        grid.removeWidget(self._filter_tabs)
        grid.removeWidget(self._filter_tools)
        grid.addWidget(self._filter_tabs, 0, 0, Qt.AlignmentFlag.AlignLeft)
        if two:
            grid.addWidget(self._filter_tools, 1, 0, Qt.AlignmentFlag.AlignLeft)
            grid.setContentsMargins(m.left(), 0, m.right(), 10)
            grid.setColumnStretch(0, 1)
        else:
            grid.addWidget(self._filter_tools, 0, 1, Qt.AlignmentFlag.AlignRight)
            grid.setContentsMargins(m.left(), 0, m.right(), 0)
            grid.setColumnStretch(0, 1)

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_filter_bar", None) and event.type() == QEvent.Type.Resize:
            self._arrange_filter_bar()
            return super().eventFilter(obj, event)
        if (
            event.type() == QEvent.Type.Resize
            and obj is self._grid_scroll.viewport()
            and self._thumbs
            and self._grid_column_count() != self._last_grid_cols
        ):
            QTimer.singleShot(0, self._reflow_grid)
        return super().eventFilter(obj, event)

    def _reflow_grid(self) -> None:
        """Re-place the thumbnails for the new width; keeps selection and pictures."""
        cols = self._grid_column_count()
        if cols == self._last_grid_cols or not self._thumbs:
            return
        self._last_grid_cols = cols
        for thumb in self._thumbs:
            self._grid.removeWidget(thumb)
        for i, thumb in enumerate(self._thumbs):
            self._grid.addWidget(thumb, i // cols, i % cols)

    def showEvent(self, event):
        super().showEvent(event)
        if self._all_files:
            QTimer.singleShot(0, self._rebuild_grid)

    def _load_more(self):
        """Charge une page supplémentaire de FileThumb."""
        self._displayed_count += self._PAGE_SIZE
        self._rebuild_grid()

    def _on_thumb_ready(self, idx: int, image: QImage):
        """Reçu depuis _ThumbnailLoader — conversion QImage → QPixmap dans le thread principal."""
        if 0 <= idx < len(self._thumbs):
            self._thumbs[idx].set_real_thumb(QPixmap.fromImage(image))

    # ── Sélection ─────────────────────────────────────────────────────────────

    def _on_thumb_toggled(self, info: dict, checked: bool) -> None:
        if checked:
            self._selected_ids.add(id(info))
        else:
            self._selected_ids.discard(id(info))
        if not self._bulk_selecting:
            self._on_selection_changed(False)

    def _selected_files(self) -> list[dict]:
        return [f for f in self._all_files if id(f) in self._selected_ids]

    def _on_selection_changed(self, _):
        n_sel = len(self._selected_ids)
        self._recover_btn.setEnabled(n_sel > 0)
        if n_sel > 0:
            self._recover_btn.setText(f"Récupérer ({n_sel})")
            plural = "s" if n_sel > 1 else ""
            self._sel_info_lbl.setText(f"{n_sel} fichier{plural} sélectionné{plural}")
        else:
            self._recover_btn.setText("Récupérer")
            self._sel_info_lbl.setText("Aucun fichier sélectionné")

        # Texte du bouton sélection : il agit sur tous les fichiers du filtre,
        # pas seulement sur ceux affichés.
        n_vis = len(self._visible_files)
        if n_vis and all(id(f) in self._selected_ids for f in self._visible_files):
            self._sel_all_btn.setText("Tout désélectionner")
        else:
            self._sel_all_btn.setText(f"Tout sélectionner ({n_vis})" if n_vis else "Tout sélectionner")

    def _select_all(self):
        ids = [id(f) for f in self._visible_files]
        select = not all(i in self._selected_ids for i in ids)
        if select:
            self._selected_ids.update(ids)
        else:
            self._selected_ids.difference_update(ids)
        self._bulk_selecting = True
        try:
            for t in self._thumbs:
                t.set_selected(select)
        finally:
            self._bulk_selecting = False
        self._on_selection_changed(False)

    # ── Export rapport ────────────────────────────────────────────────────────

    def _on_export(self):
        if not self._all_files:
            QMessageBox.information(self, "Aucun résultat", "Lancez d'abord un scan pour générer un rapport.")
            return

        path, _ = QFileDialog.getSaveFileName(
            self, "Enregistrer le rapport",
            os.path.join(os.path.expanduser("~"), f"lumina_rapport_{datetime.date.today()}.html"),
            "Rapport HTML (*.html)",
        )
        if not path:
            return

        if self._reporting_suite_enabled:
            from app.modules.reporting_suite import build_html_report

            html = build_html_report(self._all_files)
            with open(path, "w", encoding="utf-8") as fh:
                give_to_user(path)
                fh.write(html)

            msg = QMessageBox(self)
            msg.setWindowTitle("Rapport exporté")
            msg.setIcon(QMessageBox.Icon.Information)
            msg.setText("<b>Rapport enregistré avec succès.</b>")
            msg.setInformativeText(path)
            open_btn = msg.addButton("🌐  Ouvrir dans le navigateur", QMessageBox.ButtonRole.ActionRole)
            msg.addButton("Fermer", QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            if msg.clickedButton() == open_btn:
                _open_in_system(path)
            return

        # ── Comptages par catégorie ──────────────────────────────────────────
        counts: dict[str, int] = {}
        for f in self._all_files:
            ftype = f.get("type", "").upper()
            counts[ftype] = counts.get(ftype, 0) + 1

        total_kb = sum(f.get("size_kb", 0) for f in self._all_files)
        total_str = f"{total_kb / 1024:.1f} Mo" if total_kb >= 1024 else f"{total_kb} Ko"
        avg_int   = int(sum(f.get("integrity", 0) for f in self._all_files) / max(len(self._all_files), 1))
        device    = self._all_files[0].get("device", "—") if self._all_files else "—"
        now       = datetime.datetime.now().strftime("%d/%m/%Y à %H:%M")

        # ── Lignes du tableau ────────────────────────────────────────────────
        rows_html = ""
        for f in sorted(self._all_files, key=lambda x: x.get("integrity", 0), reverse=True):
            integrity = f.get("integrity", 0)
            col = "#34C759" if integrity >= 90 else ("#3B82F6" if integrity >= 60 else "#F59E0B")
            size_kb = f.get("size_kb", 0)
            size_str = f"{size_kb / 1024:.1f} Mo" if size_kb >= 1024 else f"{size_kb} Ko"
            rows_html += (
                f"<tr>"
                f"<td>{f.get('name','—')}</td>"
                f"<td>{f.get('type','—')}</td>"
                f"<td>{size_str}</td>"
                f"<td style='color:{col};font-weight:700'>{integrity}%</td>"
                f"<td style='color:#94A3B8;font-size:11px'>{f.get('device','—')}</td>"
                f"</tr>\n"
            )

        # ── Badges types ─────────────────────────────────────────────────────
        badges_html = "".join(
            f"<span class='badge'>{t} <b>{c}</b></span>"
            for t, c in sorted(counts.items(), key=lambda x: -x[1])
        )

        html = f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<title>Lumina — Rapport de scan</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: 'Segoe UI', Inter, sans-serif; background: #0F172A; color: #F1F5F9; padding: 40px; }}
  h1 {{ font-size: 26px; font-weight: 700; color: #F1F5F9; }}
  h1 span {{ color: #3B82F6; }}
  .meta {{ color: #64748B; font-size: 13px; margin-top: 6px; }}
  .stats {{ display: flex; gap: 16px; margin: 28px 0; }}
  .stat {{ background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08);
           border-radius: 12px; padding: 16px 24px; min-width: 140px; }}
  .stat .val {{ font-size: 22px; font-weight: 700; color: #F1F5F9; }}
  .stat .lbl {{ font-size: 11px; color: #64748B; margin-top: 4px; letter-spacing: .5px; text-transform: uppercase; }}
  .badges {{ margin-bottom: 24px; display: flex; flex-wrap: wrap; gap: 8px; }}
  .badge {{ background: rgba(59,130,246,0.1); border: 1px solid rgba(59,130,246,0.3);
            border-radius: 20px; padding: 4px 12px; font-size: 12px; color: #94A3B8; }}
  .badge b {{ color: #3B82F6; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  thead th {{ background: rgba(255,255,255,0.06); padding: 10px 14px; text-align: left;
              color: #64748B; font-size: 10px; letter-spacing: 1px; text-transform: uppercase; }}
  tbody tr {{ border-bottom: 1px solid rgba(255,255,255,0.05); }}
  tbody tr:hover {{ background: rgba(255,255,255,0.03); }}
  tbody td {{ padding: 9px 14px; }}
  .footer {{ margin-top: 32px; color: #334155; font-size: 11px; text-align: center; }}
</style>
</head>
<body>
  <h1>Lumina — <span>Rapport de scan</span></h1>
  <p class="meta">Généré le {now} · Périphérique : {device}</p>

  <div class="stats">
    <div class="stat"><div class="val">{len(self._all_files)}</div><div class="lbl">Fichiers trouvés</div></div>
    <div class="stat"><div class="val">{total_str}</div><div class="lbl">Volume total</div></div>
    <div class="stat"><div class="val">{avg_int}%</div><div class="lbl">Intégrité moy.</div></div>
    <div class="stat"><div class="val">{len(counts)}</div><div class="lbl">Types détectés</div></div>
  </div>

  <div class="badges">{badges_html}</div>

  <table>
    <thead><tr><th>Nom</th><th>Type</th><th>Taille</th><th>Intégrité</th><th>Source</th></tr></thead>
    <tbody>{rows_html}</tbody>
  </table>

  <p class="footer">{DISPLAY_VERSION} — Rapport généré automatiquement</p>
</body>
</html>"""

        with open(path, "w", encoding="utf-8") as fh:
            give_to_user(path)
            fh.write(html)

        msg = QMessageBox(self)
        msg.setWindowTitle("Rapport exporté")
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setText("<b>Rapport enregistré avec succès.</b>")
        msg.setInformativeText(path)
        open_btn = msg.addButton("🌐  Ouvrir dans le navigateur", QMessageBox.ButtonRole.ActionRole)
        msg.addButton("Fermer", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        if msg.clickedButton() == open_btn:
            _open_in_system(path)

    # ── Export DFXML (Digital Forensics XML) ──────────────────────────────────

    def _on_export_dfxml(self):
        """
        Generate a DFXML 1.2.0 report of the current scan results.

        Each <fileobject> carries filename, filesize, byte_runs (img_offset),
        and — when the file has been extracted with SHA-256 — a <hashdigest>.
        Lumina-specific metadata (integrity, type, simulated flag) lives under
        the `lumina:` namespace to keep the document extensible without
        violating the DFXML schema.
        """
        if not self._all_files:
            QMessageBox.information(self, "Aucun résultat", "Lancez d'abord un scan pour générer un rapport.")
            return

        default_name = f"lumina_dfxml_{datetime.date.today()}.xml"
        path, _ = QFileDialog.getSaveFileName(
            self, "Enregistrer le rapport DFXML",
            os.path.join(os.path.expanduser("~"), default_name),
            "Rapport DFXML (*.xml)",
        )
        if not path:
            return

        if self._reporting_suite_enabled:
            from app.modules.reporting_suite import emit_dfxml

            source = str(self._all_files[0].get("device", "—")) if self._all_files else "—"
            emit_dfxml(self._all_files, source, path)
            _log.info("DFXML report exported: %s (%d fileobjects)", path, len(self._all_files))

            msg = QMessageBox(self)
            msg.setWindowTitle("Rapport DFXML exporté")
            msg.setIcon(QMessageBox.Icon.Information)
            msg.setText(f"<b>{len(self._all_files)} fileobject(s) écrit(s).</b>")
            msg.setInformativeText(path)
            open_btn = msg.addButton("Ouvrir le dossier", QMessageBox.ButtonRole.ActionRole)
            msg.addButton("Fermer", QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            if msg.clickedButton() == open_btn:
                _open_in_system(os.path.dirname(path))
            return

        # ── Namespaces ──────────────────────────────────────────────────────
        ns_dfxml  = "http://www.forensicswiki.org/wiki/Category:Digital_Forensics_XML"
        ns_dc     = "http://purl.org/dc/elements/1.1/"
        ns_lumina = "https://lumina.local/dfxml-ext"
        ET.register_namespace("",       ns_dfxml)
        ET.register_namespace("dc",     ns_dc)
        ET.register_namespace("lumina", ns_lumina)

        def dfxml(tag: str) -> str:   return f"{{{ns_dfxml}}}{tag}"
        def dc(tag: str) -> str:      return f"{{{ns_dc}}}{tag}"
        def lumina(tag: str) -> str:  return f"{{{ns_lumina}}}{tag}"

        # ── Root ────────────────────────────────────────────────────────────
        root = ET.Element(dfxml("dfxml"), attrib={"xmloutputversion": "1.0"})

        now_iso = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

        meta = ET.SubElement(root, dfxml("metadata"))
        ET.SubElement(meta, dc("type")).text    = "Disk Image Carving Report"
        ET.SubElement(meta, dc("creator")).text = DISPLAY_VERSION
        ET.SubElement(meta, dc("date")).text    = now_iso

        creator = ET.SubElement(root, dfxml("creator"))
        ET.SubElement(creator, dfxml("program")).text = "Lumina"
        ET.SubElement(creator, dfxml("version")).text = VERSION
        execenv = ET.SubElement(creator, dfxml("execution_environment"))
        ET.SubElement(execenv, dfxml("os_sysname")).text = platform.system()
        ET.SubElement(execenv, dfxml("start_time")).text = now_iso

        # ── Source device metadata (from first file — all share the device) ─
        first = self._all_files[0]
        source = ET.SubElement(root, dfxml("source"))
        ET.SubElement(source, dfxml("device_name")).text  = str(first.get("device", "—"))
        ET.SubElement(source, dfxml("device_model")).text = str(first.get("model", "—"))
        ET.SubElement(source, dfxml("image_size")).text   = str(first.get("size_bytes", 0))
        ET.SubElement(source, lumina("scan_mode")).text   = (
            "quick" if first.get("simulated") else "deep"
        )
        ET.SubElement(source, lumina("file_count")).text = str(len(self._all_files))

        # ── One <fileobject> per file ───────────────────────────────────────
        for info in self._all_files:
            fo = ET.SubElement(root, dfxml("fileobject"))

            # Prefer the extracted name when available (e.g. deduped), else original
            name = info.get("extracted_name") or info.get("name", "recovered.bin")
            ET.SubElement(fo, dfxml("filename")).text = str(name)

            size_bytes = info.get("extracted_size")
            if size_bytes is None:
                size_bytes = int(info.get("size_kb", 0)) * 1024
            ET.SubElement(fo, dfxml("filesize")).text = str(size_bytes)

            byte_runs = ET.SubElement(fo, dfxml("byte_runs"))
            runs = info.get("data_runs") or []
            if runs:
                file_off = 0
                for run_offset, run_len in runs:
                    if run_len <= 0:
                        continue
                    if run_offset < 0:  # hole of a sparse file
                        file_off += run_len
                        continue
                    ET.SubElement(byte_runs, dfxml("byte_run"), attrib={
                        "file_offset": str(file_off),
                        "img_offset":  str(run_offset),
                        "len":         str(run_len),
                    })
                    file_off += run_len
            else:
                ET.SubElement(byte_runs, dfxml("byte_run"), attrib={
                    "file_offset": "0",
                    "img_offset":  str(info.get("offset", 0)),
                    "len":         str(size_bytes),
                })

            sha256 = info.get("sha256")
            if sha256:
                ET.SubElement(
                    fo, dfxml("hashdigest"), attrib={"type": "sha256"}
                ).text = sha256

            ET.SubElement(fo, lumina("integrity")).text = str(info.get("integrity", 0))
            ET.SubElement(fo, lumina("filetype")).text  = str(info.get("type", "")).upper()
            if src := info.get("source"):
                ET.SubElement(fo, lumina("source")).text = src
            if fs_name := info.get("fs"):
                ET.SubElement(fo, lumina("fs")).text = fs_name
            if mft_path := info.get("mft_path"):
                ET.SubElement(fo, lumina("mft_path")).text = mft_path
            if info.get("simulated"):
                ET.SubElement(fo, lumina("simulated")).text = "true"
            if info.get("partial") or info.get("truncated"):
                ET.SubElement(fo, lumina("partial")).text = "true"
                if reason := info.get("partial_reason"):
                    ET.SubElement(fo, lumina("partial_reason")).text = str(reason)

        # ── Serialize ───────────────────────────────────────────────────────
        ET.indent(root, space="  ")
        tree = ET.ElementTree(root)
        tree.write(path, encoding="UTF-8", xml_declaration=True)

        _log.info("DFXML report exported: %s (%d fileobjects)", path, len(self._all_files))

        msg = QMessageBox(self)
        msg.setWindowTitle("Rapport DFXML exporté")
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setText(f"<b>{len(self._all_files)} fileobject(s) écrit(s).</b>")
        msg.setInformativeText(path)
        open_btn = msg.addButton("Ouvrir le dossier", QMessageBox.ButtonRole.ActionRole)
        msg.addButton("Fermer", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        if msg.clickedButton() == open_btn:
            _open_in_system(os.path.dirname(path))

    # ── Panneau de détail ─────────────────────────────────────────────────────

    def _on_detail_requested(self, info: dict):
        """Affiche le panneau latéral avec les détails du fichier cliqué."""
        idx = next((i for i, t in enumerate(self._thumbs) if t.info is info), -1)
        pixmap = self._thumbs[idx]._thumb._pixmap if idx >= 0 else None
        self._detail_panel.show_file(info, pixmap)

    def _on_detail_recover(self, info: dict):
        """Récupération d'un seul fichier depuis le panneau de détail."""
        dest = QFileDialog.getExistingDirectory(
            self, "Choisir le dossier de destination", self._suggested_recovery_dir(),
        )
        if dest:
            self._start_extraction([info], dest)

    # ── Extraction ────────────────────────────────────────────────────────────

    def _on_recover(self):
        selected = self._selected_files()
        if not selected:
            return
        dest = QFileDialog.getExistingDirectory(
            self, "Choisir le dossier de destination", self._suggested_recovery_dir(),
        )
        if dest:
            self._start_extraction(selected, dest)

    @staticmethod
    def _suggested_recovery_dir() -> str:
        # Not created here: it may be on the very disk to recover.
        path = default_recovery_dir()
        while path and not os.path.isdir(path) and os.path.dirname(path) != path:
            path = os.path.dirname(path)
        return path

    def _start_extraction(self, selected: list[dict], dest: str):
        check = validate_recovery_destination(selected, dest)
        if check.blocked:
            _log.warning(
                "extraction_blocked destination=%s reason=%s",
                dest,
                check.message,
            )
            QMessageBox.critical(self, "Destination interdite", check.message)
            return
        if check.warning:
            reply = QMessageBox.warning(
                self,
                "Risque de récupération",
                f"{check.message}\n\nContinuer vers :\n{check.destination} ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                _log.info(
                    "extraction_cancelled_after_warning destination=%s",
                    check.destination,
                )
                return

        persist_recovery_dir(check.destination)
        dest = str(check.destination)
        _log.info(
            "extraction_start source=%s destination=%s files=%d",
            selected[0].get("device", "—") if selected else "—",
            dest,
            len(selected),
        )

        if any(f.get("simulated") for f in selected):
            reply = QMessageBox.question(
                self,
                "Scan de simulation",
                "Ce scan était en mode simulation (Scan Rapide).\n"
                "Les fichiers extraits seront des fichiers vides avec des informations de texte.\n\n"
                "Pour extraire de véritables données, utilisez le Scan Complet.\n\n"
                "Continuer quand même ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        prog = QProgressDialog(
            "Extraction en cours…", "Annuler", 0, len(selected) * 100, self
        )
        prog.setWindowTitle("Lumina — Récupération")
        prog.setWindowModality(Qt.WindowModality.WindowModal)
        prog.setMinimumDuration(0)
        prog.setValue(0)

        self._ext_worker = _ExtractionWorker(selected, dest)

        def _on_prog(n, name):
            if prog.wasCanceled():
                self._ext_worker.stop()
                return
            prog.setValue(n * 100)
            prog.setLabelText(f"Extraction de {name}…")

        def _on_file_prog(n, name, pct):
            if prog.wasCanceled():
                self._ext_worker.stop()
                return
            prog.setValue(min(len(selected) * 100, n * 100 + pct))
            prog.setLabelText(f"Extraction de {name}… {pct}%")

        prog.canceled.connect(self._ext_worker.stop)

        def _on_done(ok, fail):
            prog.setValue(len(selected) * 100)
            prog.close()
            _log.info(
                "extraction_finished destination=%s ok=%d fail=%d",
                dest, ok, fail,
            )
            # Warn about partial files before the summary dialog.
            partial_names = [
                f"{f.get('extracted_name') or f.get('name', '?')} ({f.get('partial_reason', 'partiel')})"
                for f in selected
                if f.get("partial") or f.get("truncated")
            ]
            if partial_names:
                # A big recovery can hold thousands: a dialog that tall would
                # hide its own OK button.
                shown = partial_names[:15]
                names_txt = "\n".join(f"  - {n}" for n in shown)
                if len(partial_names) > len(shown):
                    names_txt += f"\n  … et {len(partial_names) - len(shown)} autre(s)"
                QMessageBox.warning(
                    self,
                    "Fichiers récupérés partiellement",
                    "Les fichiers suivants ne sont pas complets. Leur nom de "
                    "sortie indique clairement qu'ils sont partiels :\n\n" + names_txt,
                )
            msg = QMessageBox(self)
            msg.setWindowTitle("Récupération terminée")
            if fail == 0:
                msg.setIcon(QMessageBox.Icon.Information)
                msg.setText(f"<b>{ok} fichier(s) récupéré(s) avec succès.</b>")
            else:
                msg.setIcon(QMessageBox.Icon.Warning)
                msg.setText(
                    f"<b>{ok} fichier(s) récupéré(s)</b>, "
                    f"<span style='color:{WARN}'>{fail} échec(s)</span>."
                )
            msg.setInformativeText(f"Dossier de destination :\n{dest}")
            open_btn = msg.addButton("Ouvrir le dossier", QMessageBox.ButtonRole.ActionRole)
            msg.addButton("Fermer", QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            if msg.clickedButton() == open_btn:
                _open_in_system(dest)

        self._ext_worker.progress.connect(_on_prog)
        self._ext_worker.file_progress.connect(_on_file_prog)
        self._ext_worker.finished.connect(_on_done)
        self._ext_worker.start()
        prog.exec()
