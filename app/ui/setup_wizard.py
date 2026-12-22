from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.settings import load_settings, save_settings, validate_settings
from app.ui.icons import app_icon
from app.ui.palette import ACCENT_TEXT, LED_WARN, SUB, TEXT, WARN, WARN_BG, WARN_LINE
from app.ui.titanium import ToggleSwitch
from app.ui.widgets import Card, icon_tile


def needs_setup(settings: Mapping[str, Any]) -> bool:
    return not bool(settings.get("first_launch_done")) or not bool(
        settings.get("accepted_disclaimer")
    )


class SetupWizard(QDialog):
    def __init__(self, settings: Mapping[str, Any] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._initial = validate_settings(settings)
        self.setModal(True)
        self.setWindowTitle("Configuration Lumina")
        self.setMinimumWidth(560)

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(14)
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(48, 48))
        head.addWidget(logo, alignment=Qt.AlignmentFlag.AlignTop)
        head_col = QVBoxLayout()
        head_col.setSpacing(4)
        title = QLabel("Bienvenue dans Lumina")
        title.setStyleSheet(f"color: {TEXT}; font-size: 20px; font-weight: 600;")
        subtitle = QLabel(
            "Quelques réglages avant votre première récupération. "
            "Vous pourrez les changer plus tard."
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(f"color: {SUB}; font-size: 13px;")
        slogan = QLabel("Gratuit jusqu\u2019au dernier fichier.")
        slogan.setStyleSheet(f"color: {ACCENT_TEXT}; font-size: 13px; font-weight: 600;")
        head_col.addWidget(title)
        head_col.addWidget(slogan)
        head_col.addSpacing(2)
        head_col.addWidget(subtitle)
        head.addLayout(head_col, 1)
        root.addLayout(head)
        root.addSpacing(20)

        card = Card(name="SetupCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(6)

        layout.addWidget(self._field_label("Langue"))
        self.language_combo = QComboBox()
        self.language_combo.addItem("Français", "fr")
        self.language_combo.addItem("English", "en")
        self._set_combo_value(self.language_combo, self._initial["language"])
        layout.addWidget(self.language_combo)
        layout.addSpacing(10)

        layout.addWidget(self._field_label("Dossier où enregistrer les fichiers récupérés"))
        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        self.recovery_dir_edit = QLineEdit(str(self._initial["default_recovery_dir"]))
        browse_btn = QPushButton("Parcourir…")
        browse_btn.setAutoDefault(False)
        browse_btn.clicked.connect(self._browse_recovery_dir)
        dir_row.addWidget(self.recovery_dir_edit, stretch=1)
        dir_row.addWidget(browse_btn)
        layout.addLayout(dir_row)
        layout.addSpacing(10)

        layout.addWidget(self._field_label("Moteur d'analyse"))
        self.engine_combo = QComboBox()
        self.engine_combo.addItem("Automatique (recommandé)", "auto")
        self.engine_combo.addItem("Natif rapide", "native")
        self.engine_combo.addItem("Python compatible", "python")
        self._set_combo_value(self.engine_combo, self._initial["scan_engine"])
        layout.addWidget(self.engine_combo)
        layout.addSpacing(12)

        self.prefer_image_check = ToggleSwitch(
            "Proposer une image disque avant un scan complet"
        )
        self.prefer_image_check.setChecked(bool(self._initial["prefer_image_first"]))
        layout.addWidget(self.prefer_image_check)
        root.addWidget(card)
        root.addSpacing(14)

        warn_box = QWidget()
        warn_box.setObjectName("SetupWarning")
        warn_box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        warn_box.setStyleSheet(
            f"QWidget#SetupWarning {{ background-color: {WARN_BG}; border: 1px solid {WARN_LINE};"
            f" border-left: 4px solid {LED_WARN}; border-radius: 4px; }}"
        )
        warn_lay = QHBoxLayout(warn_box)
        warn_lay.setContentsMargins(14, 12, 14, 12)
        warn_lay.setSpacing(12)
        warn_lay.addWidget(icon_tile("shield", 32, WARN), alignment=Qt.AlignmentFlag.AlignTop)
        disclaimer = QLabel(
            f"<b style='color:{TEXT}'>À savoir avant de commencer</b><br>"
            "• N'enregistrez jamais les fichiers récupérés sur le disque que vous analysez.<br>"
            "• Une récupération n'est jamais garantie.<br>"
            "• Si les données sont importantes, créez d'abord une image disque."
        )
        disclaimer.setWordWrap(True)
        disclaimer.setStyleSheet(f"color: {TEXT}; font-size: 12px;")
        warn_lay.addWidget(disclaimer, 1)
        root.addWidget(warn_box)
        root.addSpacing(12)

        self.disclaimer_check = QCheckBox("J'ai compris et j'accepte cet avertissement")
        self.disclaimer_check.setChecked(bool(self._initial["accepted_disclaimer"]))
        self.disclaimer_check.toggled.connect(self._refresh_start_enabled)
        root.addWidget(self.disclaimer_check)
        root.addSpacing(18)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch()
        quit_btn = QPushButton("Quitter")
        quit_btn.setAutoDefault(False)
        quit_btn.setMinimumWidth(96)
        quit_btn.clicked.connect(self.reject)

        self.start_btn = QPushButton("Continuer")
        self.start_btn.setProperty("primary", True)
        self.start_btn.setMinimumWidth(120)
        self.start_btn.clicked.connect(self.accept)
        actions.addWidget(quit_btn)
        actions.addWidget(self.start_btn)
        root.addLayout(actions)

        self._refresh_start_enabled()

    @staticmethod
    def _field_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet(f"color: {SUB}; font-size: 12px; font-weight: 500;")
        return label

    @staticmethod
    def _set_combo_value(combo: QComboBox, value: str) -> None:
        idx = combo.findData(value)
        combo.setCurrentIndex(max(0, idx))

    def _browse_recovery_dir(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Choisir le dossier de récupération",
            self.recovery_dir_edit.text() or str(Path.home()),
        )
        if selected:
            self.recovery_dir_edit.setText(selected)

    def _refresh_start_enabled(self) -> None:
        self.start_btn.setEnabled(self.disclaimer_check.isChecked())

    def accept(self) -> None:
        if not self.disclaimer_check.isChecked():
            QMessageBox.warning(
                self,
                "Avertissement requis",
                "Vous devez accepter l'avertissement pour continuer.",
            )
            return
        super().accept()

    def settings(self) -> dict[str, Any]:
        return validate_settings(
            {
                **self._initial,
                "language": self.language_combo.currentData(),
                "default_recovery_dir": self.recovery_dir_edit.text().strip(),
                "scan_engine": self.engine_combo.currentData(),
                "prefer_image_first": self.prefer_image_check.isChecked(),
                "accepted_disclaimer": True,
                "first_launch_done": True,
            }
        )


DialogFactory = Callable[[Mapping[str, Any], QWidget | None], Any]


def ensure_setup_complete(
    parent: QWidget | None = None,
    *,
    settings_file: str | Path | None = None,
    dialog_factory: DialogFactory | None = None,
) -> bool:
    current = load_settings(settings_file)
    if not needs_setup(current):
        return True

    factory = dialog_factory or SetupWizard
    dialog = factory(current, parent)
    result = dialog.exec()
    if result != QDialog.DialogCode.Accepted.value:
        return False

    save_settings(dialog.settings(), settings_file)
    return True
