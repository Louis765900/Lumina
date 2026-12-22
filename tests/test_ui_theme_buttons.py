"""Buttons of message boxes must be wide enough for their text."""

import pytest

pytest.importorskip("PyQt6.QtWidgets")


def test_message_box_buttons_are_not_cut(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QMessageBox

    from app.ui.theme import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    box = QMessageBox()
    names = ("Relancer en administrateur", "Continuer sans", "Quitter")
    buttons = [box.addButton(name, QMessageBox.ButtonRole.AcceptRole) for name in names]
    box.show()
    app.processEvents()
    for button in buttons:
        assert button.width() >= button.fontMetrics().horizontalAdvance(button.text()) + 28
    box.close()
