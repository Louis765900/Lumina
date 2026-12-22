from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal

from app.core.disk_detector import DiskDetector

_running: set[QThread] = set()


def start_and_keep(thread: QThread) -> None:
    """
    Start *thread* and hold it until it ends. Qt aborts the whole program when
    a running thread is deleted, which happens if the window that asked for it
    is closed first (a dying disk can take a minute to answer).
    """
    _running.add(thread)
    thread.finished.connect(lambda: _running.discard(thread))
    thread.start()


class DiskListWorker(QThread):
    loaded = pyqtSignal(list, str)

    def run(self) -> None:
        try:
            self.loaded.emit(DiskDetector.list_disks(), "")
        except Exception as exc:
            self.loaded.emit([], str(exc))
