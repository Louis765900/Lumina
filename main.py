"""
Lumina - Data Recovery v2.0.0
Point d'entrée : vérification des droits admin + bootstrap Qt.
"""

import faulthandler
import os
import sys
import threading
import time
import traceback

from app.core.platform import (
    adopt_user_session,
    give_folder_to_user,
    is_admin,
    log_dir,
    request_elevation,
    settings_dir,
)
from app.core.version import VERSION

# Avant tout le reste : dossiers et session de la personne qui a lancé Lumina.
sys.argv = adopt_user_session(sys.argv)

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


_COMMANDS = {"scan", "list-disks", "recover", "info", "image", "version"}


def _continue_without_rights() -> bool:
    """Offer to start again as administrator; True to go on without the rights."""
    from PyQt6.QtWidgets import QMessageBox

    windows = sys.platform == "win32"
    msg = QMessageBox()
    msg.setWindowTitle("Lumina")
    msg.setIcon(QMessageBox.Icon.Warning)
    msg.setText("<b style='font-size:14px;'>Lumina a besoin des droits d'administrateur</b>")
    text = "Ils servent à lire directement les disques, et rien n'est jamais écrit dessus.<br><br>"
    if windows:
        text += "Cliquez sur <b>Relancer</b>, puis acceptez la demande de Windows."
    else:
        text += (
            "Cliquez sur <b>Relancer</b>, puis tapez le mot de passe de votre ordinateur.<br><br>"
            "Sans ces droits, Lumina peut seulement analyser une image de disque."
        )
    msg.setInformativeText(text)
    relaunch = msg.addButton("Relancer en administrateur", QMessageBox.ButtonRole.AcceptRole)
    without = None
    if not windows:
        without = msg.addButton("Continuer sans", QMessageBox.ButtonRole.DestructiveRole)
    msg.addButton("Quitter", QMessageBox.ButtonRole.RejectRole)
    msg.setDefaultButton(relaunch)

    while True:
        msg.exec()
        if msg.clickedButton() is without and without is not None:
            return True
        if msg.clickedButton() is not relaunch or request_elevation():
            return False
        if windows:
            return False
        _startup("droits refusés")
        msg.setText("<b style='font-size:14px;'>Lumina n'a pas obtenu ces droits</b>")
        if sys.platform.startswith("linux"):
            msg.setInformativeText(
                "Le mot de passe n'a pas été accepté, ou votre système ne sait pas le demander "
                "(<code>pkexec</code> absent). Vous pouvez aussi lancer Lumina depuis un "
                "terminal : <code>sudo lumina</code>"
            )


def main():
    if sys.platform != "win32" and len(sys.argv) > 1 and sys.argv[1] in _COMMANDS:
        # The packages install one program: « lumina scan … » works in a terminal.
        from app.cli.main import main as cli

        sys.exit(cli())
    _startup(f"démarrage Lumina {VERSION} (admin={is_admin()}, exe={sys.executable})")
    from PyQt6.QtCore import QTimer, qInstallMessageHandler
    from PyQt6.QtWidgets import QApplication

    qInstallMessageHandler(_qt_message_handler)
    app = QApplication(sys.argv)
    app.setApplicationName("Lumina")
    app.setApplicationVersion(VERSION)
    app.setOrganizationName("Lumina Data Recovery")
    app.setDesktopFileName("io.github.louis765900.lumina")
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

    # Thème : style Fusion, couleurs claires, police du système, styles.qss
    from app.ui.theme import apply_theme

    apply_theme(app)

    trying = os.environ.get("LUMINA_TRY_WINDOW") == "1"  # scripts/try_package.py

    # Vérification des droits administrateur (root sur Linux et macOS)
    if not trying and not is_admin() and not _continue_without_rights():
        _startup("pas administrateur : arrêt")
        sys.exit(0)

    if sys.platform != "win32":
        import atexit

        for folder in (settings_dir(), log_dir()):
            give_folder_to_user(folder)
            atexit.register(give_folder_to_user, folder)

    # A crash during a disk rescue may have left Windows' automatic mounting off.
    try:
        from app.core import mount_guard

        if mount_guard.supported():
            mount_guard.restore()
    except Exception:
        pass

    from app.ui.setup_wizard import ensure_setup_complete

    _startup("assistant de configuration")
    if not trying and not ensure_setup_complete():
        _startup("assistant fermé : arrêt")
        sys.exit(0)

    # Lancer la fenêtre principale
    from app.ui.main_window import MainWindow

    _startup("création de la fenêtre")
    window = MainWindow()
    window.show()
    # Lumi's guided tour, the first time (or where it was left).
    QTimer.singleShot(3000, app.quit) if trying else QTimer.singleShot(
        450, window.maybe_start_tour
    )
    _startup("fenêtre affichée")
    code = app.exec()
    _startup(f"fermeture normale (code {code})")
    _leave(code)


def _leave(code: int) -> None:
    """
    End now, without waiting for a disk that does not answer: Qt aborts when
    the window is deleted while a listing still runs in it.
    """
    import logging

    from app.core.platform import give_folder_to_user, log_dir, settings_dir

    logging.shutdown()
    for folder in (settings_dir(), log_dir()):
        give_folder_to_user(folder)
    os._exit(code)


if __name__ == "__main__":
    main()
