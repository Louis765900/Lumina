"""
Qt aborts the whole program when a running thread is deleted. Each case runs
in its own process, on a list of disks that takes a while to come.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("PyQt6.QtWidgets")

_START = """
import gc, os, sys, time
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication
from app.core.disk_detector import DiskDetector
app = QApplication([])
DiskDetector.list_disks = staticmethod(lambda: (time.sleep(0.3), [])[1])
DiskDetector.list_physical_disks = staticmethod(lambda: (time.sleep(0.3), [])[1])
def turn(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
"""

# The first listing is over, but the window has not heard of it yet.
_REFRESH = """
from app.ui.{module} import {screen}
screen = {screen}()
screen.{refresh}()
time.sleep(0.6)
screen.{refresh}()
turn(0.8)
assert screen._disk_worker is None
"""

_CLOSED_DIALOG = """
from app.ui.imaging_dialog import ImagingDialog
dialog = ImagingDialog()
turn(0.05)
dialog.close()
dialog.deleteLater()
del dialog
gc.collect()
turn(0.8)
"""

# As the tests do: the window goes, the listings of its screens go on.
_WINDOW_DELETED = """
from app.ui.main_window import MainWindow
window = MainWindow()
window.show()
turn(0.05)
window.hide()
window.deleteLater()
del window
gc.collect()
turn({after})
"""

_QUIT = """
import main
from app.ui.main_window import MainWindow
window = MainWindow()
window.show()
app.processEvents()
main._leave(0)
"""


@pytest.mark.parametrize(
    "code",
    [
        _REFRESH.format(module="screen_home", screen="HomeScreen", refresh="refresh_disks"),
        _REFRESH.format(module="screen_sd_card", screen="SdCardScreen", refresh="refresh"),
        _REFRESH.format(module="screen_repair", screen="RepairScreen", refresh="_load_disks"),
        _CLOSED_DIALOG,
        _WINDOW_DELETED.format(after=1.5),
        _WINDOW_DELETED.format(after=0.05),
        _QUIT,
    ],
    ids=["home", "sd", "repair", "closed-dialog", "window-deleted", "exit-while-listing", "quit"],
)
def test_no_abort(code: str, tmp_path: Path):
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "HOME": str(tmp_path),
        "APPDATA": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path),
        "XDG_DATA_HOME": str(tmp_path),
    }
    done = subprocess.run(
        [sys.executable, "-c", _START + code],
        cwd=Path(__file__).parent.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-2000:]
