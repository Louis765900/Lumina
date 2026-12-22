from __future__ import annotations

import json

import pytest

try:
    import PyQt6.QtWidgets  # noqa: F401
    HAS_PYQT6_WIDGETS = True
except (ImportError, OSError):
    HAS_PYQT6_WIDGETS = False

needs_widgets = pytest.mark.skipif(
    not HAS_PYQT6_WIDGETS,
    reason="requires PyQt6 display stack (libEGL)",
)

from app.core.i18n import t  # noqa: E402
from app.core.native.settings import get_scan_engine  # noqa: E402
from app.core.recovery import (  # noqa: E402
    default_recovery_dir,
    ensure_lumina_log,
    persist_recovery_dir,
    validate_recovery_destination,
)
from app.core.settings import (  # noqa: E402
    default_settings,
    is_demo_enabled,
    load_settings,
    save_settings,
    validate_settings,
)
from app.workers.scan_worker import ScanWorker  # noqa: E402


def test_settings_load_missing_file_uses_safe_defaults(tmp_path):
    settings = load_settings(tmp_path / "missing.json")

    assert settings["language"] == "fr"
    assert settings["scan_engine"] == "auto"
    assert settings["prefer_image_first"] is True
    assert settings["accepted_disclaimer"] is False
    assert settings["first_launch_done"] is False


def test_settings_save_and_load_roundtrip(tmp_path):
    path = tmp_path / "settings.json"

    saved = save_settings(
        {
            "language": "en",
            "default_recovery_dir": r"D:\Recovered",
            "scan_engine": "native",
            "prefer_image_first": False,
            "accepted_disclaimer": True,
            "first_launch_done": True,
        },
        path,
    )

    assert saved == load_settings(path)
    assert json.loads(path.read_text(encoding="utf-8"))["scan_engine"] == "native"


def test_settings_corrupt_json_falls_back_to_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{not-json", encoding="utf-8")

    assert load_settings(path) == default_settings()


def test_settings_invalid_values_fall_back_safely():
    settings = validate_settings(
        {
            "language": "de",
            "default_recovery_dir": "",
            "scan_engine": "turbo",
            "prefer_image_first": "yes",
            "accepted_disclaimer": 1,
            "first_launch_done": None,
        }
    )

    assert settings["language"] == "fr"
    assert settings["scan_engine"] == "auto"
    assert settings["prefer_image_first"] is True
    assert settings["accepted_disclaimer"] is False
    assert settings["first_launch_done"] is False


def test_persisted_scan_engine_is_used_when_env_override_absent(tmp_path):
    path = tmp_path / "settings.json"
    save_settings({"scan_engine": "python"}, path)

    assert get_scan_engine({}, settings_file=path) == "python"


def test_i18n_falls_back_to_french():
    assert t("settings.language", "de") == "Langue"
    assert t("missing.key", "en") == "missing.key"


def test_demo_disabled_by_default():
    assert is_demo_enabled({}) is False
    assert is_demo_enabled({"LUMINA_ENABLE_DEMO": "0"}) is False
    assert is_demo_enabled({"LUMINA_ENABLE_DEMO": "1"}) is True


def test_simulate_true_is_impossible_without_demo_env(monkeypatch):
    monkeypatch.delenv("LUMINA_ENABLE_DEMO", raising=False)

    with pytest.raises(ValueError, match="LUMINA_ENABLE_DEMO"):
        ScanWorker({"device": "demo.img"}, simulate=True)


def test_simulation_guard_emits_no_fake_results_in_production(monkeypatch):
    monkeypatch.delenv("LUMINA_ENABLE_DEMO", raising=False)
    worker = ScanWorker({"device": "demo.img"}, simulate=False)
    batches: list[list[dict]] = []
    worker.files_batch_found.connect(batches.append)

    with pytest.raises(RuntimeError, match="LUMINA_ENABLE_DEMO"):
        worker._run_simulation()

    assert batches == []


@needs_widgets
def test_quick_scan_user_path_does_not_start_demo_worker(monkeypatch, qapp):
    from app.ui.screen_scan import ScanScreen

    class _Signal:
        def connect(self, _callback):
            return None

    class _FakeWorker:
        created: list[tuple[dict, bool]] = []

        def __init__(self, disk, simulate=False, preloaded_files=None):
            self.progress = _Signal()
            self.status_text = _Signal()
            self.files_batch_found = _Signal()
            self.finished = _Signal()
            self.error = _Signal()
            self.notice = _Signal()
            self.started = False
            self.preloaded_files = preloaded_files
            type(self).created.append((disk, simulate))

        def start(self):
            self.started = True

    monkeypatch.delenv("LUMINA_ENABLE_DEMO", raising=False)
    monkeypatch.setattr("app.ui.screen_scan.ScanWorker", _FakeWorker)
    screen = ScanScreen()
    _ = screen  # widget created; no qtbot needed

    screen.start_scan({"device": "sample.img", "size_gb": 1, "scan_mode": "quick"})

    assert _FakeWorker.created
    assert _FakeWorker.created[0][1] is False


def test_quick_scan_ntfs_uses_metadata_parser_only(monkeypatch, qapp, tmp_path):
    calls = {"enumerate": 0}

    class _FakeParser:
        name = "NTFS"

        def enumerate_files(self, stop_flag, progress_cb, file_found_cb):
            calls["enumerate"] += 1
            progress_cb(50)
            file_found_cb(
                {
                    "name": "deleted.docx",
                    "type": "DOCX",
                    "offset": 4096,
                    "size_kb": 12,
                    "device": "disk.img",
                    "integrity": 85,
                    "source": "mft",
                    "fs": "NTFS",
                    "data_runs": [(4096, 4096)],
                }
            )
            progress_cb(100)
            return 1

    image = tmp_path / "ntfs.img"
    image.write_bytes(b"NTFS test image")
    monkeypatch.setattr("app.core.fs_parser.detect_fs", lambda _raw, _fd: _FakeParser())

    def _file_carver_should_not_run():
        raise AssertionError("quick scan must not instantiate FileCarver")

    monkeypatch.setattr("app.core.file_carver.FileCarver", _file_carver_should_not_run)

    worker = ScanWorker({"device": str(image), "scan_mode": "quick"})
    batches: list[list[dict]] = []
    worker.files_batch_found.connect(batches.append)

    worker._run_real()

    assert batches
    assert calls["enumerate"] == 1
    assert batches[0][0]["source"] == "mft"
    assert "simulated" not in batches[0][0]


def test_quick_scan_unsupported_emits_no_results_and_no_fake(monkeypatch, qapp, tmp_path):
    image = tmp_path / "fat.img"
    image.write_bytes(b"not ntfs")
    monkeypatch.setattr("app.core.fs_parser.detect_fs", lambda _raw, _fd: None)

    def _file_carver_should_not_run():
        raise AssertionError("quick scan must not instantiate FileCarver")

    monkeypatch.setattr("app.core.file_carver.FileCarver", _file_carver_should_not_run)

    worker = ScanWorker({"device": str(image), "scan_mode": "quick"})
    batches: list[list[dict]] = []
    statuses: list[str] = []
    errors: list[str] = []
    worker.files_batch_found.connect(batches.append)
    worker.status_text.connect(statuses.append)
    worker.error.connect(errors.append)

    worker._run_real()

    assert batches == []
    assert any("Scan rapide non disponible pour cette source" in msg for msg in statuses)
    assert errors == ["Scan rapide non disponible pour cette source. Lancez un scan profond."]


def test_quick_scan_metadata_exception_emits_error_without_fake(monkeypatch, qapp, tmp_path):
    class _ExplodingParser:
        name = "NTFS"

        def enumerate_files(self, stop_flag, progress_cb, file_found_cb):
            raise RuntimeError("MFT read failed")

    image = tmp_path / "ntfs-broken.img"
    image.write_bytes(b"broken ntfs")
    monkeypatch.setattr("app.core.fs_parser.detect_fs", lambda _raw, _fd: _ExplodingParser())

    def _file_carver_should_not_run():
        raise AssertionError("quick scan must not instantiate FileCarver")

    monkeypatch.setattr("app.core.file_carver.FileCarver", _file_carver_should_not_run)

    worker = ScanWorker({"device": str(image), "scan_mode": "quick"})
    batches: list[list[dict]] = []
    statuses: list[str] = []
    errors: list[str] = []
    worker.files_batch_found.connect(batches.append)
    worker.status_text.connect(statuses.append)
    worker.error.connect(errors.append)

    worker._run_real()

    assert batches == []
    assert any("NTFS : erreur pendant l'analyse des metadonnees" in msg for msg in statuses)
    assert errors == ["Scan rapide non disponible pour cette source. Lancez un scan profond."]


@needs_widgets
def test_first_launch_false_triggers_setup_wizard_and_saves_settings(tmp_path):
    from PyQt6.QtWidgets import QDialog

    from app.ui.setup_wizard import ensure_setup_complete

    path = tmp_path / "settings.json"
    save_settings({"first_launch_done": False, "accepted_disclaimer": False}, path)
    calls = {"shown": 0}

    class _FakeWizard:
        def __init__(self, settings, parent=None):
            calls["shown"] += 1
            assert settings["first_launch_done"] is False

        def exec(self):
            return QDialog.DialogCode.Accepted

        def settings(self):
            return {
                "language": "en",
                "default_recovery_dir": r"D:\Recovered",
                "scan_engine": "python",
                "prefer_image_first": False,
                "accepted_disclaimer": True,
                "first_launch_done": True,
            }

    assert ensure_setup_complete(settings_file=path, dialog_factory=_FakeWizard) is True
    saved = load_settings(path)
    assert calls["shown"] == 1
    assert saved["language"] == "en"
    assert saved["scan_engine"] == "python"
    assert saved["accepted_disclaimer"] is True
    assert saved["first_launch_done"] is True


@needs_widgets
def test_completed_setup_does_not_show_wizard(tmp_path):
    from app.ui.setup_wizard import ensure_setup_complete

    path = tmp_path / "settings.json"
    save_settings({"first_launch_done": True, "accepted_disclaimer": True}, path)

    def _should_not_be_called(_settings, _parent=None):
        raise AssertionError("wizard should not be shown")

    assert ensure_setup_complete(settings_file=path, dialog_factory=_should_not_be_called) is True


@needs_widgets
def test_setup_wizard_requires_disclaimer(qapp, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from app.ui.setup_wizard import SetupWizard

    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda _parent, title, message: warnings.append((title, message)),
    )

    wizard = SetupWizard({"accepted_disclaimer": False})
    wizard.show()  # ensure widget is realized (no qtbot needed)

    assert not wizard.start_btn.isEnabled()
    wizard.accept()
    assert wizard.result() == 0
    assert warnings

    wizard.disclaimer_check.setChecked(True)
    assert wizard.start_btn.isEnabled()
    settings = wizard.settings()
    assert settings["accepted_disclaimer"] is True
    assert settings["first_launch_done"] is True


def test_recovery_destination_is_created_and_valid(tmp_path):
    dest = tmp_path / "new-recovery-folder"

    check = validate_recovery_destination(
        [{"device": r"\\.\PhysicalDrive9", "name": "a.bin"}],
        dest,
    )

    assert check.blocked is False
    assert dest.is_dir()


def test_recovery_blocks_same_logical_source_drive(tmp_path):
    drive = tmp_path.drive
    if not drive:
        pytest.skip("drive-letter check is Windows-specific")
    dest = tmp_path / "recovered"

    check = validate_recovery_destination([{"device": drive}], dest)

    assert check.blocked is True
    assert check.message == "Vous ne pouvez pas récupérer sur le disque source"


def test_recovery_warns_for_image_on_same_drive(tmp_path, monkeypatch):
    monkeypatch.setattr("app.core.recovery.PLATFORM", "win32")
    image = tmp_path / "source.img"
    image.write_bytes(b"image")
    dest = tmp_path / "recovered"

    check = validate_recovery_destination([{"device": str(image)}], dest)

    assert check.blocked is False
    assert check.warning is True
    assert "même lettre de lecteur" in check.message


def test_recovery_dir_persistence_uses_last_folder(tmp_path):
    settings_file = tmp_path / "settings.json"
    dest = tmp_path / "last"

    persist_recovery_dir(dest, settings_file)

    assert default_recovery_dir(settings_file) == str(dest)


def test_lumina_log_is_created(tmp_path):
    log_path = ensure_lumina_log(tmp_path)

    assert log_path.exists() or log_path.parent.exists()
    assert log_path.name == "lumina.log"


@needs_widgets
def test_empty_extraction_worker_does_not_crash(qapp, tmp_path):
    from app.ui.screen_results import _ExtractionWorker

    finished: list[tuple[int, int]] = []
    worker = _ExtractionWorker([], str(tmp_path))
    worker.finished.connect(lambda ok, fail: finished.append((ok, fail)))

    worker.run()

    assert finished == [(0, 0)]


@needs_widgets
def test_extraction_worker_streams_full_file_without_500mb_cap(qapp, tmp_path):
    from app.ui.screen_results import _ExtractionWorker

    source = tmp_path / "source.img"
    payload = (b"0123456789ABCDEFGHIJ" * 110)[:2048]
    source.write_bytes(payload)
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    worker = _ExtractionWorker([], str(out_dir))
    worker._CHUNK = 17
    progress: list[int] = []
    info = {
        "name": "full.bin",
        "device": str(source),
        "offset": 0,
        "size_kb": 2,
    }

    worker._extract(info, progress.append)

    assert "truncated" not in info
    assert "partial" not in info
    assert info["extracted_size"] == len(payload)
    assert (out_dir / "full.bin").read_bytes() == payload
    assert progress[-1] == 100


@needs_widgets
def test_extraction_worker_marks_and_names_partial_files(qapp, tmp_path):
    from app.ui.screen_results import _ExtractionWorker

    source = tmp_path / "short.img"
    source.write_bytes(b"too short")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    worker = _ExtractionWorker([], str(out_dir))
    info = {
        "name": "short.bin",
        "device": str(source),
        "offset": 0,
        "size_kb": 1,
    }

    worker._extract(info)

    assert info["partial"] is True
    assert "Source terminee" in info["partial_reason"]
    assert info["extracted_name"] == "short_PARTIEL.bin"
    assert info["extracted_size"] == len(b"too short")
    assert (out_dir / "short_PARTIEL.bin").read_bytes() == b"too short"
    assert not (out_dir / "short.bin").exists()


@needs_widgets
def test_scan_screen_live_table_release_guard(qapp):
    from PyQt6.QtWidgets import QLabel

    from app.core.version import DISPLAY_VERSION, VERSION
    from app.ui.main_window import Sidebar
    from app.ui.screen_scan import ScanScreen

    screen = ScanScreen()
    assert VERSION == "2.0.0"
    assert screen._MAX_LOG_ROWS == 800
    assert [
        screen._log_table.horizontalHeaderItem(i).text()
        for i in range(screen._log_table.columnCount())
    ] == ["Type", "Nom du fichier", "Ext.", "Taille", "Statut"]

    long_name = (
        "photo_de_mariage_avec_un_nom_extremement_long_qui_ne_doit_jamais_"
        "chevaucher_les_colonnes_de_la_table_finale.jpg"
    )
    batch = [
        {
            "name": long_name if i == ScanScreen._MAX_LOG_ROWS + 24 else f"file_{i}.jpg",
            "type": "JPG",
            "size_kb": 1,
            "integrity": 90,
        }
        for i in range(ScanScreen._MAX_LOG_ROWS + 25)
    ]

    screen._on_batch(batch)
    screen._flush_found()  # rows are drawn by a timer, a few times a second

    assert screen._found_count == len(batch)
    assert screen._log_table.rowCount() == ScanScreen._MAX_LOG_ROWS
    last_row = screen._log_table.rowCount() - 1
    assert screen._log_table.item(last_row, 1).toolTip() == long_name
    assert screen._log_table.item(last_row, 3).text() == "1 Ko"
    assert screen._log_table.item(last_row, 4).text() == "Excellent"

    sidebar = Sidebar()
    labels = [lbl.text() for lbl in sidebar.findChildren(QLabel)]
    assert DISPLAY_VERSION in labels


def test_overlapping_screen_transitions_do_not_crash(qapp, monkeypatch):
    """A transition started while another runs used to deleteLater() an effect
    Qt had already deleted, which aborts PyQt6."""
    from PyQt6.QtTest import QTest

    from app.core.disk_detector import DiskDetector
    from app.ui.main_window import MainWindow

    monkeypatch.setattr(DiskDetector, "list_disks", staticmethod(lambda *a, **k: []))
    win = MainWindow()
    win.show()
    win._fade_to(1)
    QTest.qWait(50)  # mid fade-out
    win._fade_to(2)
    QTest.qWait(30)
    win._fade_to(6)
    QTest.qWait(600)
    assert win._stack.currentIndex() == 6
    assert win._stack.graphicsEffect() is None
    win.close()


def test_results_grid_reflows_when_detail_panel_opens(qapp, tmp_path, monkeypatch):
    """Opening the detail panel narrows the grid: columns are recomputed and
    the selection survives (it used to be lost on every column change)."""
    from PyQt6.QtTest import QTest

    import app.ui.screen_results as screen_results

    monkeypatch.setattr(screen_results, "_HISTORY_PATH", str(tmp_path / "history.json"))
    screen = screen_results.ResultsScreen()
    screen.resize(1100, 700)
    screen.show()
    files = [
        {"name": f"f{i}.pdf", "type": "PDF", "offset": i * 4096, "size_kb": 4,
         "device": str(tmp_path / "none.img"), "integrity": 90}
        for i in range(12)
    ]
    screen.load_results(files)
    QTest.qWait(100)
    wide = screen._last_grid_cols
    screen._thumbs[1].set_selected(True)
    screen._on_detail_requested(screen._thumbs[1].info)
    # The panel slides in: give a slow machine (Windows CI) up to 3 s.
    for _ in range(60):
        QTest.qWait(50)
        if screen._last_grid_cols < wide:
            break
    assert screen._last_grid_cols < wide
    assert screen._grid_scroll.horizontalScrollBar().maximum() == 0
    assert [t.is_selected() for t in screen._thumbs].count(True) == 1
    assert screen._thumbs[1].is_selected()
    screen.close()


def test_scan_screen_absorbs_a_flood_of_batches_quickly():
    """A finished native scan sends thousands of batches at once."""
    import time

    from app.ui.screen_scan import ScanScreen

    screen = ScanScreen()
    t0 = time.monotonic()
    for k in range(2000):
        screen._on_batch(
            [{"name": f"f{k}_{i}.jpg", "type": "JPG", "size_kb": 10, "integrity": 90}
             for i in range(50)]
        )
    screen._flush_found()
    assert time.monotonic() - t0 < 10
    assert screen._found_count == 100_000
    assert screen._log_table.rowCount() == ScanScreen._MAX_LOG_ROWS
    assert screen._log_table.item(ScanScreen._MAX_LOG_ROWS - 1, 1).text() == "f1999_49.jpg"
    assert "100000" in screen._counter_lbl.text()


def test_select_all_takes_every_filtered_file_not_only_the_first_page(qapp, tmp_path, monkeypatch):
    """A rescue holds thousands of photos: "Tout sélectionner" must take all
    of them, keep them across pages and filters, and "Récupérer" must
    extract them all."""
    import app.ui.screen_results as screen_results

    monkeypatch.setattr(screen_results, "_HISTORY_PATH", str(tmp_path / "history.json"))
    screen = screen_results.ResultsScreen()
    files = [
        {"name": f"recovered_jpg_{i:04d}.jpg", "type": "JPG", "offset": i * 4096,
         "size_kb": 4, "device": str(tmp_path / "none.img"), "integrity": 90}
        for i in range(1200)
    ] + [
        {"name": f"doc_{i}.pdf", "type": "PDF", "offset": 10**8 + i * 4096,
         "size_kb": 4, "device": str(tmp_path / "none.img"), "integrity": 90}
        for i in range(30)
    ]
    screen.load_results(files)
    screen._search.setText("jpg")
    assert len(screen._thumbs) == screen._PAGE_SIZE
    assert screen._sel_all_btn.text() == "Tout sélectionner (1200)"

    screen._select_all()
    assert "1200" in screen._recover_btn.text()
    assert all(t.is_selected() for t in screen._thumbs)

    screen._load_more()                       # next page: still selected
    assert all(t.is_selected() for t in screen._thumbs)
    screen._thumbs[0].set_selected(False)     # one unticked by hand
    assert "1199" in screen._recover_btn.text()

    screen._search.setText("")                # PDFs shown, photos stay selected
    assert "1199" in screen._recover_btn.text()

    got: list[list[dict]] = []
    monkeypatch.setattr(screen_results.QFileDialog, "getExistingDirectory",
                        lambda *a, **k: str(tmp_path / "out"))
    monkeypatch.setattr(screen, "_start_extraction", lambda sel, dest: got.append(sel))
    screen._on_recover()
    assert len(got[0]) == 1199
    assert {f["type"] for f in got[0]} == {"JPG"}

    screen._search.setText("jpg")
    screen._select_all()                      # completes the selection
    assert screen._sel_all_btn.text() == "Tout désélectionner"
    screen._select_all()
    assert not screen._selected_ids
    screen.close()
