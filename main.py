"""
Lumina - Data Recovery v2.0.0-rc2
Point d'entrée : vérification des droits admin + bootstrap Qt.
"""

import faulthandler
import os
import sys
import threading
import time
import traceback

from app.core.platform import is_admin, log_dir, request_elevation
from app.core.version import VERSION

# ── Traces de plantage ───────────────────────────────────────────────────────
# Tout est écrit dans le dossier « logs » à côté de Lumina.exe : startup.log
# (étapes du démarrage), lumina_crash.log (erreur Python), lumina_faults.log
# (plantage natif, message fatal de Qt).

_FAULT_FILE = None


def _logs_path(name: str) -> str | None:
    try:
        folder = log_dir()
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, name)
    except Exception:
        return None


def _startup(step: str) -> None:
    path = _logs_path("startup.log")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {step}\n")
    except Exception:
        pass


def _desktop_dirs() -> list[str]:
    home = os.path.expanduser("~")
    dirs = [os.path.join(home, "Desktop")]
    onedrive = os.environ.get("ONEDRIVE")
    if onedrive:
        dirs += [os.path.join(onedrive, "Bureau"), os.path.join(onedrive, "Desktop")]
    return [d for d in dirs if os.path.isdir(d)]


def _global_exception_handler(exc_type, exc_value, exc_tb):
    text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    targets = [p for p in [_logs_path("lumina_crash.log")] if p]
    targets += [os.path.join(d, "lumina_crash.log") for d in _desktop_dirs()]
    for path in targets:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} Lumina {VERSION}\n{text}\n")
        except Exception:
            pass


def _thread_exception_handler(args):
    if args.exc_type is SystemExit:
        return
    _global_exception_handler(args.exc_type, args.exc_value, args.exc_traceback)


def _install_crash_traces() -> None:
    global _FAULT_FILE
    sys.excepthook = _global_exception_handler
    threading.excepthook = _thread_exception_handler
    path = _logs_path("lumina_faults.log")
    if path:
        try:
            _FAULT_FILE = open(path, "a", encoding="utf-8")  # noqa: SIM115 - kept open
            faulthandler.enable(file=_FAULT_FILE, all_threads=True)
        except Exception:
            _FAULT_FILE = None


def _qt_message_handler(mode, context, message):
    from PyQt6.QtCore import QtMsgType

    if mode in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        _startup(f"Qt {mode.name}: {message}")


_install_crash_traces()


# ── Point d'entrée ───────────────────────────────────────────────────────────


def main():
    _startup(f"démarrage Lumina {VERSION} (admin={is_admin()}, exe={sys.executable})")
    from PyQt6.QtCore import qInstallMessageHandler
    from PyQt6.QtWidgets import QApplication, QMessageBox

    qInstallMessageHandler(_qt_message_handler)
    app = QApplication(sys.argv)
    app.setApplicationName("Lumina")
    app.setApplicationVersion(VERSION)
    app.setOrganizationName("Lumina Data Recovery")
    if sys.platform == "win32":
        # Own taskbar entry and icon instead of python.exe's when run from source.
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Lumina.DataRecovery")
        except (AttributeError, OSError):
            pass
    from app.ui.icons import app_icon

    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)

    # Charger la feuille de style
    qss_path = os.path.join(os.path.dirname(__file__), "app", "ui", "styles.qss")
    try:
        with open(qss_path, encoding="utf-8") as f:
            app.setStyleSheet(f.read())
    except FileNotFoundError:
        app.setStyleSheet("QWidget { background-color: #0D0E1A; color: #FFFFFF; }")

    # Vérification des droits administrateur (root sur POSIX)
    if not is_admin():
        msg = QMessageBox()
        msg.setWindowTitle("Droits insuffisants — Lumina")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText("<b style='font-size:14px;'>Lumina nécessite les droits Administrateur</b>")
        msg.setInformativeText(
            "La lecture des disques bruts est une opération privilégiée.<br><br>"
            "Cliquez sur <b>Relancer</b> pour obtenir l'invite UAC (Windows) "
            "ou la fenêtre d'élévation (macOS) automatiquement. "
            "Sur Linux, redémarrez via <code>sudo</code>."
        )
        relaunch = msg.addButton("↑  Relancer en Admin", QMessageBox.ButtonRole.AcceptRole)
        msg.addButton("Quitter", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(relaunch)
        msg.exec()

        _startup("pas administrateur")
        if msg.clickedButton() == relaunch:
            params = " ".join(f'"{a}"' for a in sys.argv)
            request_elevation(params)
        sys.exit(0)

    # A crash during a disk rescue may have left Windows' automatic mounting off.
    try:
        from app.core import mount_guard

        if mount_guard.supported():
            mount_guard.restore()
    except Exception:
        pass

    from app.ui.setup_wizard import ensure_setup_complete

    _startup("assistant de configuration")
    if not ensure_setup_complete():
        _startup("assistant fermé : arrêt")
        sys.exit(0)

    # Lancer la fenêtre principale
    from app.ui.main_window import MainWindow

    _startup("création de la fenêtre")
    window = MainWindow()
    window.show()
    _startup("fenêtre affichée")
    code = app.exec()
    _startup(f"fermeture normale (code {code})")
    sys.exit(code)


if __name__ == "__main__":
    main()
